<template>
  <div class="cst-container" :class="isDarkMode ? 'dark-mode' : 'light-mode'">
    <div class="sidebar">
      <div class="sidebar-header">
        <div class="sidebar-title-row">
          <h2>
            <n-icon color="var(--accent-primary)"><BrainCircuit /></n-icon>
            代理辅助平台
          </h2>
          <n-tag
            :type="isRunning ? 'primary' : 'default'"
            round
            :bordered="false"
            size="medium"
          >
            {{ isRunning ? "AI 引擎运转中" : "系统空闲" }}
          </n-tag>
        </div>
      </div>

      <n-scrollbar style="flex: 1; min-height: 0; padding-right: 16px">
        <div v-if="torchAddonAvailable === false" class="addon-banner">
          <div class="addon-banner-title">
            {{ torchAddonInstalled ? "PyTorch 可选组件已禁用" : "未安装 PyTorch 可选组件" }}
          </div>
          <div class="addon-banner-desc">
            神经网络代理推理、3D 扫描与在线演化依赖 PyTorch 选装包，其余 CST 优化和数据库功能不受影响。
          </div>
          <router-link :to="{ name: 'Settings' }">
            <n-button size="tiny" secondary type="warning">前往设置查看组件</n-button>
          </router-link>
        </div>
        <n-form label-placement="top" :show-feedback="false">
          <router-link :to="{ name: 'CstOpt', query: { bo: 'online' } }">
            <n-button block secondary type="primary" style="margin-bottom: 12px">新建混合代理 BO</n-button>
          </router-link>
<!-- ================= 模块 1: 左侧面板 - 在线微调验证配置 (Online Learning) ================= -->
          <n-card class="modern-card" size="small">
            <template #header>
              <span
                class="card-title"
                style="display: flex; align-items: center; gap: 6px"
              >
                <n-icon><Network /></n-icon> 在线微调 (Online Learning)
              </span>
            </template>
            <template #header-extra
              ><n-switch v-model:value="config.online.enable" size="small"
            /></template>
            <div v-if="config.online.enable" class="inner-panel">
              <div
                style="
                  font-size: 13px;
                  color: var(--n-text-color-3);
                  margin-bottom: 12px;
                "
              >
                <b>在线微调引擎</b>:
                代理初筛 + CST 真实物理校验，结合经验回放机制微调网络权重。
              </div>
              <n-form-item label="CST 项目路径 (用于真机校验)">
                <n-input-group>
                  <n-input
                    v-model:value="config.online.cstPath"
                    placeholder="请输入完整的 .cst 路径"
                    clearable
                  />
                  <n-button type="primary" secondary @click="browseOnlineCstPath">
                    <template #icon><n-icon><FolderOpen /></n-icon></template>
                    浏览
                  </n-button>
                </n-input-group>
              </n-form-item>

              <n-form-item label="任务自定义名称 (留空则自动生成)">
                <n-input
                  v-model:value="config.online.taskName"
                  placeholder="例如：效率提升实验_V1"
                />
              </n-form-item>

              <n-form-item label="历史任务恢复 (重载图表数据)">
                <n-input-group>
                  <n-select
                    v-model:value="selectedHistoryTaskId"
                    :disabled="isRunning"
                    :options="historyTaskOptions"
                    :placeholder="historyListError ? '读取历史任务失败' : '选择历史记录…'"
                    filterable
                    clearable
                    style="flex: 1"
                  />
                  <n-button v-if="historyListError" @click="fetchHistoryTasks" secondary type="info">重试</n-button>
                  <n-button v-else @click="restoreHistoryTask" :disabled="isRunning || !selectedHistoryTaskId || !isModelLoaded"
                    :title="isModelLoaded ? '核对任务模型后重载图表' : '请先加载历史任务对应的模型'" secondary type="info">重载图表</n-button>
                </n-input-group>
              </n-form-item>
              
              <n-button 
                type="primary" 
                secondary 
                block 
                @click="showOnlineConfigModal = true" 
                style="margin-top: 8px; font-weight: bold;"
              >
                <template #icon><n-icon><Settings2 /></n-icon></template>
                打开高级验证控制台
              </n-button>
            </div>
            <div
              v-else
              style="
                padding: 12px;
                text-align: center;
                color: var(--n-text-color-3);
                font-size: 14px;
              "
            >
              纯离线预测模式 (高速探索)
            </div>
          </n-card>
<!-- ================= 模块 2: 左侧面板 - 进化策略与遗传算子 (Evolution Strategy) ================= -->
          <n-card class="modern-card" size="small" style="margin-top: 16px">
            <template #header>
              <span
                class="card-title"
                style="display: flex; align-items: center; gap: 6px"
              >
                <n-icon><Settings2 /></n-icon> 进化策略 (Evolution Strategy)
              </span>
            </template>
            <n-form-item>
              <template #label
                >自适应变异机制
                <n-tooltip trigger="hover">
                  <template #trigger>
                    <n-icon size="14" class="help-tip-icon"><HelpCircle /></n-icon>
                  </template>
                  均匀(探索) -> 布雷德(局部) -> 降低变异率(微调)
                </n-tooltip></template
              >
              <SegmentedToggle
                v-model="config.algo.useAdaptiveMut"
                :options="ADAPTIVE_MUT_OPTIONS"
                size="small"
                aria-label="自适应变异机制"
              />
            </n-form-item>
            <div
              v-if="config.algo.useAdaptiveMut"
              class="strategy-phase-panel"
            >
              <div
                style="
                  display: flex;
                  justify-content: space-between;
                  font-size: 13px;
                  margin-bottom: 8px;
                "
              >
                <div style="color: var(--accent-primary); font-weight: bold">
                  探索 ({{ Math.round(config.algo.mutPhases[0] * 100) }}%)
                </div>
                <div style="color: var(--accent-success); font-weight: bold">收敛</div>
                <div style="color: var(--accent-amber); font-weight: bold">
                  微调 ({{ Math.round(100 - config.algo.mutPhases[1] * 100) }}%)
                </div>
              </div>
              <n-slider
                v-model:value="config.algo.mutPhases"
                range
                :step="0.05"
                :min="0"
                :max="1"
              />
            </div>
            <n-collapse style="margin-top: 16px">
              <n-collapse-item title="基础遗传算子配置" name="basic">
                <n-grid :x-gap="12" :y-gap="4" :cols="2">
                  <n-gi
                    ><n-form-item label="种群大小 (Pop)"
                      ><n-input-number
                        v-model:value="config.algo.popSize"
                        :min="5"
                        :max="500" /></n-form-item
                  ></n-gi>
                  <n-gi
                    ><n-form-item label="进化代数 (Gen)"
                      ><n-input-number
                        v-model:value="config.algo.nGen"
                        :min="1"
                        :max="500" /></n-form-item
                  ></n-gi>
                  <n-gi
                    ><n-form-item label="交叉率 (PC)"
                      ><n-input-number
                        v-model:value="config.algo.pc"
                        :step="0.05"
                        :min="0"
                        :max="1"
                        :show-button="false" /></n-form-item
                  ></n-gi>
                  <n-gi
                    ><n-form-item label="变异率 (PM)"
                      ><n-input-number
                        v-model:value="config.algo.pm"
                        :step="0.05"
                        :min="0"
                        :max="1"
                        :show-button="false" /></n-form-item
                  ></n-gi>
                </n-grid>
              </n-collapse-item>
            </n-collapse>
          </n-card>
        </n-form>
<!-- ================= 模块 3: 左侧面板 - 预训练模型拓扑与精度属性 (Model Meta) ================= -->
        <n-card
          v-if="isModelLoaded"
          class="modern-card"
          size="small"
          style="margin-bottom: 16px"
        >
          <template #header>
            <span
              class="card-title"
              style="display: flex; align-items: center; gap: 6px"
            >
              <n-icon><Cpu /></n-icon> 模型结构与精度
            </span>
          </template>
          <n-descriptions
            label-placement="top"
            size="small"
            :column="2"
            bordered
          >
            <n-descriptions-item label="拓扑结构" :span="2">
              <div
                v-if="currentModelConfig?.meta?.topology?.includes('Shared')"
                style="display: flex; flex-direction: column"
              >
                <div
                  class="topology-flow-panel"
                  style="
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    gap: 8px;
                    padding: 8px;
                  "
                >
                  <n-tag type="info" size="small" :bordered="false" strong>
                    输入 ({{
                      currentModelConfig.meta.topology.split("-")[0]
                    }}维)
                  </n-tag>
                  <span style="color: var(--text-muted); font-weight: 600"
                    >→</span
                  >
                  <n-tag type="success" size="small" :bordered="false" strong>
                    主干:
                    {{
                      currentModelConfig.meta.topology.match(
                        /\((.*?)\)/,
                      )?.[1] || "..."
                    }}
                  </n-tag>
                </div>

                <div style="display: flex; align-items: flex-start; gap: 8px">
                  <div
                    style="
                      width: 20px;
                      height: 25px;
                      border-left: 2px solid var(--n-border-color);
                      border-bottom: 2px solid var(--n-border-color);
                      border-bottom-left-radius: 6px;
                      margin-left: 16px;
                      margin-top: -4px;
                    "
                  ></div>
                  <div
                    style="
                      display: flex;
                      flex-wrap: wrap;
                      gap: 6px;
                      padding-top: 10px;
                      flex: 1;
                    "
                  >
                    <n-tag size="tiny" type="warning" :bordered="false"
                      >分类头</n-tag
                    >
                    <n-tag
                      v-for="out in currentModelConfig.outputs"
                      :key="out.name"
                      size="tiny"
                      type="primary"
                      :bordered="false"
                    >
                      回归 ({{ out.display.split("(")[0] }})
                    </n-tag>
                  </div>
                </div>
              </div>
              <span v-else>{{
                currentModelConfig?.meta?.topology ?? "--"
              }}</span>
            </n-descriptions-item>

            <n-descriptions-item label="激活函数" :span="2">
              <div
                v-if="currentModelConfig?.meta?.activation?.includes('/')"
                style="
                  display: flex;
                  gap: 8px;
                  align-items: center;
                  justify-content: center;
                "
              >
                <n-tag size="small" type="default" :bordered="false">
                  主干:
                  {{ currentModelConfig.meta.activation.split("/")[0].trim() }}
                </n-tag>
                <span style="color: var(--n-text-color-3); font-size: 14px"
                  >+</span
                >
                <n-tag size="small" type="error" :bordered="false">
                  输出:
                  {{ currentModelConfig.meta.activation.split("/")[1].trim() }}
                </n-tag>
              </div>
              <span v-else>{{
                currentModelConfig?.meta?.activation ?? "--"
              }}</span>
            </n-descriptions-item>

            <n-descriptions-item label="训练损失 (Loss)" :span="1">
              <span style="font-family: var(--font-mono); font-size: 14px">
                {{ currentModelConfig?.meta?.train_loss ?? "--" }}
              </span>
            </n-descriptions-item>

            <n-descriptions-item
              :label="
                '评估 (' + (currentModelConfig?.meta?.metric_name ?? 'R²') + ')'
              "
              :span="1"
            >
              <span
                class="text-neon-green"
                style="
                  font-weight: bold;
                  font-size: 18px;
                  font-family: var(--font-mono);
                "
              >
                {{
                  currentModelConfig?.meta?.metric_value ??
                  currentModelConfig?.meta?.r2 ??
                  (currentModelConfig?.meta?.evaluation_status === "not_evaluated" ? "未评估" : "--")
                }}
              </span>
            </n-descriptions-item>
          </n-descriptions>
        </n-card>
<!-- ================= 模块 4: 左侧面板 - 全局参数敏感度图表 (Global SHAP) ================= -->
        <n-card
          v-if="isModelLoaded"
          class="modern-card"
          size="small"
          style="margin-top: 16px"
          data-focus-id="nn-sensitivity"
        >
          <template #header>
            <div
              style="
                display: flex;
                justify-content: space-between;
                align-items: center;
                width: 100%;
              "
            >
              <span
                class="card-title"
                style="display: flex; align-items: center; gap: 6px"
              >
                全局参数敏感度 (Gradient Sensitivity)
              </span>
              <n-button
                quaternary
                circle
                size="small"
                @click="toggleFullscreen"
                title="全屏查看"
                ><n-icon><Maximize /></n-icon
              ></n-button>
            </div>
          </template>
          <div class="text-sub">{{ gradientHint || "各输出头分别计算绝对梯度占比，再对非零输出头取平均。" }}</div>
          <div
            ref="globalImportanceChartRef"
            class="echarts-container"
            style="width: 100%; height: 320px"
          >
            <span style="color: gray; font-size: 13px"
              >图表占位区：等待 ECharts 渲染</span
            >
          </div>
        </n-card>
<!-- ================= 模块 5: 左侧面板 - 动态寻优目标设定与权重分配 ================= -->
        <n-card
          v-if="optimizableTargets.length > 0"
          class="modern-card"
          size="small"
          style="margin-top: 16px"
        >
          <template #header>
            <span
              class="card-title"
              style="display: flex; align-items: center; gap: 6px"
            >
              <n-icon><Target /></n-icon> 演化寻优目标 (自适应)
            </span>
          </template>

          <div
            v-if="hasFrequencyTarget && !config.online.enable"
            class="frequency-target-panel"
          >
            <div
              style="
                font-size: 14px;
                font-weight: bold;
                color: var(--accent-success);
                margin-bottom: 8px;
                display: flex;
                justify-content: space-between;
              "
            >
              <span>频点锁定 (Target)</span>
            </div>
            <n-input-number
              v-model:value="config.algo.targetFreq"
              placeholder="请填写目标频率"
              :step="0.01"
              size="small"
            >
              <template #suffix>{{ frequencyUnit }}</template>
            </n-input-number>
          </div>

          <div
            v-for="(out, index) in optimizableTargets"
            :key="index"
            style="margin-bottom: 16px"
          >
            <div
              style="
                display: flex;
                justify-content: space-between;
                font-size: 13px;
                margin-bottom: 4px;
              "
            >
              <span>
                {{ out.display }}
                <span style="color:var(--n-text-color-3)">
                  （{{ config.online.enable ? ({target:"逼近", minimize:"最小化", maximize:"最大化",display_only:"仅展示"}[onlineTarget(out.name)?.mode] || "按在线配置") : /freq|频率/i.test(out.name) ? "逼近" : "最大化" }}权重）
                </span>
              </span>
              <span
                :style="{
                  color:
                    index === 0
                      ? 'var(--accent-success)'
                      : index === 1
                        ? 'var(--accent-primary)'
                        : 'var(--accent-amber)',
                  fontWeight: 'bold',
                }"
              >
                {{ (config.online.enable ? onlineTarget(out.name)?.weight : config.algo.weights[out.name]) ?? 0 }}%
              </span>
            </div>
            <n-slider
              :value="config.online.enable ? onlineTarget(out.name)?.weight : config.algo.weights[out.name]"
              @update:value="setWeight(out.name, $event)"
              :step="5"
              :min="0"
              :max="100"
              :disabled="isRunning || (!config.online.enable && optimizableTargets.length === 1)"
            />
          </div>
        </n-card>
      </n-scrollbar>
<!-- ================= 模块 6: 左侧面板 - 核心演化引擎控制 (启动/终止/清空) ================= -->
      <div class="action-area" style="display: flex; gap: 12px">
        <n-button
          v-if="!isRunning"
          type="primary"
          size="large"
          class="start-btn"
          @click="startOptimization"
          style="flex: 1"
        >
          <template #icon
            ><n-icon><Play /></n-icon
          ></template>
          启动神经网络反向演化
        </n-button>
        <n-button
          v-else
          type="error"
          size="large"
          class="start-btn"
          @click="stopOptimization"
          :disabled="!currentTaskId"
          style="flex: 1"
        >
          <template #icon
            ><n-icon><StopCircle /></n-icon
          ></template>
          强制终止 (Kill)
        </n-button>

        <n-button
          v-if="!isRunning"
          type="default"
          size="large"
          class="clear-data-btn"
          @click="clearAllData"
          title="清空图表数据"
        >
          <template #icon
            ><n-icon><Trash2 /></n-icon
          ></template>
        </n-button>
      </div>
    </div>

    <div class="main-content">
<!-- ================= 模块 7: 右侧大屏 - 模型加载与切换控制台 ================= -->
      <n-card
        class="modern-card"
        size="small"
        style="margin-bottom: 12px; flex-shrink: 0"
      >
        <div
          style="
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 16px;
          "
        >
          <n-select
            v-model:value="currentModelKey"
            :disabled="isRunning || modelSwitching"
            :options="modelOptions"
            size="large"
            placeholder="请选择预训练的神经网络模型"
            style="flex: 1"
          />
          <n-button type="primary" secondary size="large" :loading="modelSwitching" :disabled="isRunning || modelSwitching || !currentModelKey || !torchAddonAvailable" @click="loadModel">
            <template #icon><n-icon><FolderOpen /></n-icon></template>
            加载 / 切换模型
          </n-button>
        </div>
      </n-card>

      <div v-if="!isModelLoaded" class="empty-state">
        <n-icon size="60" color="var(--n-text-color-3)"><Box /></n-icon>
        <p v-if="modelsLoading">正在读取模型列表…</p>
        <template v-else-if="modelListError">
          <p role="status">{{ modelListError }}</p>
          <n-button size="small" secondary @click="fetchModelsList">重新读取模型列表</n-button>
        </template>
        <p v-else-if="!modelOptions.length">当前模型目录没有可供选择的模型。</p>
        <p v-else-if="!torchAddonAvailable">加载模型需要先在设置中安装并启用 PyTorch 组件。</p>
        <p v-else>请先从上方选择并加载一个预训练的神经网络代理模型。</p>
      </div>

      <n-tabs
        v-else
        v-model:value="activeTab"
        type="segment"
        animated
        class="nn-workspace-tabs"
        style="flex: 1; display: flex; flex-direction: column; min-height: 0"
      >
<!-- ================= 模块 8: 视图 A - 代理反向演化监控台 (GA Inverse) ================= -->
        <n-tab-pane
          name="inverse"
          tab="反向演化 (GA Inverse)"
          display-directive="show"
        >
          <div
            style="
              display: flex;
              flex-direction: column;
              gap: 12px;
              padding-right: 8px;
              padding-bottom: 24px;
            "
          >
            <n-alert v-if="replayNotice" type="warning" role="status">{{ replayNotice }}</n-alert>
            <n-grid :x-gap="12" :cols="4">
              <n-gi :span="3">
                <n-card
                  class="modern-card"
                  size="small"
                  title="物理参数边界 (Bounds)"
                >
                  <n-grid :x-gap="12" :y-gap="8" :cols="4">
                    <n-gi v-for="(param, index) in currentParams" :key="index">
                      <div class="param-bound-box">
                        <div class="param-name">{{ param.name }}</div>
                        <n-grid :x-gap="8" :cols="2">
                          <n-gi>
                            <n-input-number
                              v-model:value="param.min"
                              :show-button="false"
                              size="small"
                            >
                              <template #prefix>
                                <span
                                  style="
                                    color: var(--n-text-color-3);
                                    font-size: 13px;
                                    margin-right: 4px;
                                  "
                                  >Min</span
                                >
                              </template>
                            </n-input-number>
                          </n-gi>
                          <n-gi>
                            <n-input-number
                              v-model:value="param.max"
                              :show-button="false"
                              size="small"
                            >
                              <template #prefix>
                                <span
                                  style="
                                    color: var(--n-text-color-3);
                                    font-size: 13px;
                                    margin-right: 4px;
                                  "
                                  >Max</span
                                >
                              </template>
                            </n-input-number>
                          </n-gi>
                        </n-grid>
                      </div>
                    </n-gi>
                  </n-grid>
                </n-card>
              </n-gi>
              <n-gi :span="1">
                <n-card
                  class="modern-card"
                  size="small"
                  title="实时演化状态"
                  style="height: 100%; display: flex; flex-direction: column"
                >
                  <n-statistic label="进化进度 (Gen)">
                    <n-progress
                      type="line"
                      :percentage="
                        Math.round((currentGen / config.algo.nGen) * 100)
                      "
                      :height="8"
                      status="success"
                      style="margin-top: 4px"
                    >
                      <span class="text-neon-white" style="font-size: 16px"
                        >{{ currentGen }} / {{ config.algo.nGen }}</span
                      >
                    </n-progress>
                  </n-statistic>
                  <n-statistic
                    label="全局最优解 (最高综合得分)"
                    style="margin-top: 8px"
                  >
                    <div
                      style="
                        display: flex;
                        flex-direction: column;
                        gap: 4px;
                        margin-top: 6px;
                      "
                    >
                      <div
                        v-if="bestGlobalMetrics.eff != null"
                        style="display: flex; align-items: baseline; gap: 8px"
                      >
                        <span
                          style="
                            font-size: 14px;
                            color: var(--n-text-color-3);
                            width: 36px;
                          "
                          >效率</span
                        >
                        <span class="text-neon-green" style="font-size: 20px"
                          >{{ Number(bestGlobalMetrics.eff * efficiencyDisplayScale).toFixed(2) }} %</span
                        >
                      </div>

                      <div
                        v-if="bestGlobalMetrics.power != null"
                        style="display: flex; align-items: baseline; gap: 8px"
                      >
                        <span
                          style="
                            font-size: 14px;
                            color: var(--n-text-color-3);
                            width: 36px;
                          "
                          >功率</span
                        >
                        <span
                          class="text-neon-orange"
                          style="font-size: 20px"
                          >{{ formatPower(bestGlobalMetrics.power) }}</span
                        >
                      </div>

                      <div
                        v-if="bestGlobalMetrics.freq != null"
                        style="display: flex; align-items: baseline; gap: 8px"
                      >
                        <span
                          style="
                            font-size: 14px;
                            color: var(--n-text-color-3);
                            width: 36px;
                          "
                          >频率</span
                        >
                        <span class="text-neon-blue" style="font-size: 20px"
                          >{{ Number(bestGlobalMetrics.freq * frequencyDisplayScale).toFixed(3) }} {{ frequencyUnit }}</span
                        >
                      </div>

                      <div
                        v-if="
                          bestGlobalMetrics.eff == null &&
                          bestGlobalMetrics.power == null &&
                          bestGlobalMetrics.freq == null
                        "
                      >
                        <span class="text-neon-green" style="font-size: 20px"
                          >--</span
                        >
                      </div>

                      <div
                        v-if="bestGlobalMetrics.params"
                        style="
                          margin-top: 12px;
                          padding-top: 12px;
                          border-top: 1px dashed var(--n-border-color);
                        "
                      >
                        <div
                          style="
                            font-size: 13px;
                            color: var(--n-text-color-3);
                            margin-bottom: 8px;
                            font-weight: bold;
                          "
                        >
                          最优参数组合 (Opt Params)
                        </div>
                        <div style="display: flex; flex-wrap: wrap; gap: 6px">
                          <n-tag
                            v-for="(val, key) in bestGlobalMetrics.params"
                            :key="key"
                            size="small"
                            type="primary"
                            :bordered="false"
                            style="font-family: var(--font-mono)"
                          >
                            {{
                              currentParams.find((p) => p.cstName === key)
                                ?.name || key
                            }}:
                            <span style="font-weight: bold; margin-left: 4px">
                              {{ typeof val === 'number' ? (val % 1 === 0 ? val : val.toFixed(3)) : val }}
                            </span>
                          </n-tag>
                        </div>
                      </div>
                    </div>
                  </n-statistic>

                  <div
                    v-if="config.online.enable"
                    style="
                      margin-top: auto;
                      padding-top: 12px;
                      border-top: 1px dashed var(--n-border-color);
                    "
                  >
                    <div
                      style="
                        font-size: 13px;
                        color: var(--n-text-color-3);
                        margin-bottom: 4px;
                        font-weight: bold;
                      "
                    >
                      微调终端 (Online Logs)
                    </div>
                    <div class="online-log-box">
                      <div
                        v-for="(log, idx) in onlineLogs"
                        :key="idx"
                        style="
                          font-size: 13px;
                          font-family: var(--font-mono);
                          color: var(--accent-success);
                          line-height: 1.5;
                          white-space: nowrap;
                          overflow: hidden;
                          text-overflow: ellipsis;
                        "
                      >
                        > {{ log }}
                      </div>
                      <div
                        v-if="onlineLogs.length === 0"
                        style="
                          font-size: 13px;
                          color: var(--n-text-color-3);
                          font-family: var(--font-mono);
                        "
                      >
                        Awaiting Engine Instructions...
                      </div>
                    </div>
                  </div>
                </n-card>
              </n-gi>
            </n-grid>

            <n-grid
              :x-gap="12"
              :cols="2"
              style="height: 500px; flex-shrink: 0; margin-bottom: 12px"
            >
              <n-gi>
                <n-card
                  class="chart-card"
                  content-style="padding: 0; display: flex; flex-direction: column;"
                  style="height: 100%"
                  data-focus-id="nn-parallel"
                >
                  <div class="card-header" style="flex-wrap: wrap; gap: 8px">
                    <span class="card-title"
                      ><n-icon><Network /></n-icon> 平行坐标系
                      (多维参数耦合分析)</span
                    >
                    <n-space align="center" :size="6">
                      <n-popselect
                        v-model:value="selectedParallelInputs"
                        multiple
                        :options="
                          currentParams.map((p) => ({
                            label: p.name,
                            value: p.cstName,
                          }))
                        "
                        @update:value="updateParallelChartAxes"
                      >
                        <n-button size="tiny" secondary type="info"
                          >选择变量 ({{
                            selectedParallelInputs.length
                          }})</n-button
                        >
                      </n-popselect>
                      <n-popselect
                        v-model:value="selectedParallelOutputs"
                        multiple
                        :options="parallelOutputOptions"
                        @update:value="updateParallelChartAxes"
                      >
                        <n-button size="tiny" secondary type="success"
                          >选择目标 ({{
                            selectedParallelOutputs.length
                          }})</n-button
                        >
                      </n-popselect>
                      <n-button
                        size="tiny"
                        type="warning"
                        secondary
                        @click="clearParallelBrush"
                        >清除框选</n-button
                      >
                      <n-button
                        quaternary
                        circle
                        size="small"
                        @click="toggleFullscreen"
                        title="全屏查看"
                        ><n-icon><Maximize /></n-icon
                      ></n-button>
                    </n-space>
                  </div>
                  <div
                    ref="parallelChartRef"
                    :class="'echarts-container'"
                  ></div>
                </n-card>
              </n-gi>

              <n-gi>
                <n-card
                  class="chart-card"
                  content-style="padding: 0; display: flex; flex-direction: column;"
                  style="height: 100%"
                  data-focus-id="nn-heatmap"
                >
                  <div class="card-header">
                    <span class="card-title"
                      ><n-icon><Grid /></n-icon> 当前代相关性热力图
                      (Pearson)</span
                    >
                    <n-button
                      quaternary
                      circle
                      size="small"
                      @click="toggleFullscreen"
                      title="全屏查看"
                      ><n-icon><Maximize /></n-icon
                    ></n-button>
                  </div>
                  <div
                    style="
                      flex: 1;
                      position: relative;
                      min-width: 0;
                      min-height: 0;
                    "
                  >
                    <div
                      ref="correlationHeatmapRef"
                      class="chart-surface-fill"
                    >
                      <span class="chart-placeholder-text"
                        >图表占位区：等待 ECharts 渲染</span
                      >
                    </div>
                  </div>
                </n-card>
              </n-gi>
            </n-grid>

            <n-grid :x-gap="12" :cols="2" style="height: 500px; flex-shrink: 0">
              <n-gi>
                <n-card
                  class="chart-card"
                  content-style="padding: 0; display: flex; flex-direction: column;"
                  style="height: 100%"
                  data-focus-id="nn-pareto"
                >
                  <div class="card-header">
                    <span class="card-title"
                      ><n-icon><ScatterChart /></n-icon> 代际样本散点图</span
                    >
                    <n-space align="center" :size="6">
                      <n-select
                        v-model:value="scatterX"
                        :options="scatterAxisOptions"
                        size="small"
                        style="width: 130px"
                        placeholder="X轴"
                        @update:value="updateScatterChart"
                      />
                      <n-icon size="14" color="var(--n-text-color-3)"
                        ><Repeat
                      /></n-icon>
                      <n-select
                        v-model:value="scatterY"
                        :options="scatterAxisOptions"
                        size="small"
                        style="width: 130px"
                        placeholder="Y轴"
                        @update:value="updateScatterChart"
                      />
                      <n-button
                        quaternary
                        circle
                        size="small"
                        @click="toggleFullscreen"
                        title="全屏查看"
                        ><n-icon><Maximize /></n-icon
                      ></n-button>
                    </n-space>
                  </div>
                  <div ref="paretoChartRef" :class="'echarts-container'"></div>
                </n-card>
              </n-gi>
              <n-gi>
                <n-card
                  class="chart-card"
                  content-style="padding: 0; display: flex; flex-direction: column;"
                  style="height: 100%"
                  data-focus-id="nn-boxplot"
                >
                  <div class="card-header">
                    <span class="card-title"
                      ><n-icon><BarChart2 /></n-icon> 代际收敛箱线图</span
                    >
                    <n-space align="center" :size="6">
                      <n-select
                        v-model:value="boxplotTarget"
                        :options="outputOptions"
                        size="small"
                        style="width: 130px"
                        placeholder="分析目标"
                        @update:value="updateBoxplotChart"
                      />
                      <n-button
                        quaternary
                        circle
                        size="small"
                        @click="toggleFullscreen"
                        title="全屏查看"
                        ><n-icon><Maximize /></n-icon
                      ></n-button>
                    </n-space>
                  </div>
                  <div ref="boxplotChartRef" :class="'echarts-container'"></div>
                </n-card>
              </n-gi>
            </n-grid>
            <n-card
              v-if="config.online.enable"
              class="chart-card"
              size="small"
              data-focus-id="nn-online"
              style="margin-top: 12px; height: 300px; flex-shrink: 0;"
              content-style="padding: 0; display: flex; flex-direction: column;"
            >
              <div class="card-header">
                <span class="card-title" style="color: var(--accent-amber);">
                  <n-icon><Activity /></n-icon> 在线微调动态监控 (Surrogate Fine-tuning)
                </span>
                <n-button quaternary circle size="small" @click="toggleFullscreen" title="全屏查看">
                  <n-icon><Maximize /></n-icon>
                </n-button>
              </div>
              <div v-if="onlineLossData.note" class="text-sub">{{onlineLossData.note}}</div>
              <div ref="onlineLossChartRef" class="echarts-container" style="flex: 1"></div>
            </n-card>
          </div>
        </n-tab-pane>
<!-- ================= 模块 9: 视图 B - 正向快速推演与地形扫描 (Forward Prediction) ================= -->
        <n-tab-pane
          name="forward"
          tab="正向预测 (Prediction)"
          display-directive="show"
        >
          <div style="display: flex; height: 100%; gap: 16px">
            <n-card
              class="modern-card"
              size="small"
              style="
                width: 280px;
                display: flex;
                flex-direction: column;
                flex-shrink: 0;
                height: calc(100vh - 180px);
              "
              content-style="display: flex; flex-direction: column; padding: 12px; overflow: hidden;"
            >
              <template #header
                ><span class="card-title">快速参数验证</span></template
              >

              <n-scrollbar style="flex: 1; padding-right: 12px">
                <n-form label-placement="top" size="small">
                  <n-form-item
                    v-for="(param, index) in currentParams"
                    :key="index"
                    :label="param.name"
                    style="margin-bottom: 12px"
                  >
                    <n-input-number
                      v-model:value="param.predValue"
                      :step="0.5"
                      style="width: 100%"
                    />
                  </n-form-item>
                </n-form>
              </n-scrollbar>

              <div style="flex-shrink: 0; margin-top: 12px">
                <n-button
                  type="primary"
                  size="large"
                  block
                  style="font-weight: bold"
                  @click="predictSingle"
                >
                  <template #icon
                    ><n-icon><BrainCircuit /></n-icon
                  ></template>
                  执行预测
                </n-button>
              </div>
            </n-card>

            <div
              style="
                flex: 1;
                display: flex;
                flex-direction: column;
                gap: 16px;
                min-width: 0;
                height: calc(100vh - 180px);
              "
            >
              <n-card
                class="chart-card"
                size="small"
                style="flex-shrink: 0"
                content-style="padding: 16px;"
              >
                <div
                  style="
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    margin-bottom: 16px;
                    font-weight: bold;
                  "
                >
                  <n-icon size="18" color="var(--accent-success)"><Activity /></n-icon>
                  实时推演结果
                </div>

                <n-grid
                  :cols="currentModelConfig?.outputs?.length || 1"
                  :x-gap="16"
                >
                  <n-gi
                    v-for="(out, index) in currentModelConfig?.outputs"
                    :key="index"
                  >
                    <div class="prediction-tile">
                      <div class="prediction-tile-label">
                        {{
                          out.display || out.name
                        }}
                      </div>

                      <div
                        :style="{
                          color:
                            index === 0
                              ? 'var(--accent-success)'
                              : index === 1
                                ? 'var(--accent-amber)'
                                : 'var(--accent-primary)',
                        }"
                        style="
                          font-size: 32px;
                          font-weight: 900;
                          font-family: var(--font-mono);
                          line-height: 1;
                        "
                      >
                        {{ predictionResults[out.name.toLowerCase()] || "--" }}
                      </div>

                      <div
                        v-if="out.name === 'Frequency' && freqDeltaText"
                        :class="freqStatusClass"
                        style="font-size: 13px; margin-top: 8px"
                      >
                        {{ freqDeltaText }}
                      </div>
                    </div>
                  </n-gi>
                </n-grid>
              </n-card>

              <div style="flex: 1; display: flex; gap: 16px; min-height: 0">
                <n-card
                  class="chart-card"
                  size="small"
                  data-focus-id="nn-local-shap"
                  style="
                    flex: 1;
                    display: flex;
                    flex-direction: column;
                    min-height: 0;
                    min-width: 0;
                  "
                  content-style="padding: 16px; display: flex; flex-direction: column;"
                >
                  <div
                    style="
                      display: flex;
                      align-items: center;
                      justify-content: space-between;
                      margin-bottom: 12px;
                      flex-shrink: 0;
                    "
                  >
                    <span class="card-title card-title-inline">
                      <n-icon size="16"><BarChart2 /></n-icon>
                      <span>局部梯度占比</span>
                    </span>
                    <n-space align="center" :size="6">
                      <n-select
                        v-model:value="localShapTarget"
                        :options="outputOptions"
                        size="small"
                        style="width: 130px"
                        placeholder="分析目标"
                        @update:value="predictSingle"
                      />
                      <n-button
                        quaternary
                        circle
                        size="small"
                        @click="toggleFullscreen"
                        title="全屏查看"
                        ><n-icon><Maximize /></n-icon
                      ></n-button>
                    </n-space>
                  </div>
                  <div
                    ref="shapWaterfallChartRef"
                    class="echarts-container"
                    style="width: 100%; flex: 1"
                  >
                    <span style="color: gray; font-size: 13px"
                      >图表占位区：等待 ECharts 渲染</span
                    >
                  </div>
                </n-card>

                <n-card
                  class="chart-card"
                  size="small"
                  data-focus-id="nn-3d"
                  style="
                    flex: 1;
                    display: flex;
                    flex-direction: column;
                    min-height: 0;
                    min-width: 0;
                  "
                  content-style="padding: 0; display: flex; flex-direction: column;"
                >
                  <div class="card-header" style="flex-shrink: 0">
                    <span class="card-title"
                      ><n-icon><Box /></n-icon> 3D 参数地形扫描</span
                    >
                    <n-space align="center" :size="6">
                      <n-select
                        v-model:value="scanZ"
                        :options="outputOptions"
                        size="small"
                        style="width: 140px"
                        placeholder="Z轴(输出)"
                      />
                      <n-select
                        v-model:value="scanX"
                        :options="paramOptions"
                        size="small"
                        style="width: 130px"
                        placeholder="X轴(输入)"
                      />
                      <n-select
                        v-model:value="scanY"
                        :options="paramOptions"
                        size="small"
                        style="width: 130px"
                        placeholder="Y轴(输入)"
                      />
                      <n-button
                        type="info"
                        secondary
                        size="small"
                        @click="generate3DScan"
                        >渲染</n-button
                      >
                      <n-button
                        quaternary
                        circle
                        size="small"
                        @click="toggleFullscreen"
                        title="全屏查看"
                        ><n-icon><Maximize /></n-icon
                      ></n-button>
                    </n-space>
                  </div>
                  <div
                    ref="surfaceChartRef"
                    class="echarts-container surface-stage"
                  ></div>
                </n-card>
              </div>
            </div>
          </div>
        </n-tab-pane>
      </n-tabs>
    </div>
<!-- ================= 模块 10: 独立弹窗 - 物理验证与 CST 微调参数控制台 ================= -->
<n-modal
      v-model:show="showOnlineConfigModal"
      preset="card"
      title="物理验证与微调控制台"
      :style="modalFrostedStyle"
      :mask-style="maskFrostedStyle"
      :bordered="false"
      size="huge"
    >
      <div class="validation-intro-panel">
        <span style="font-size: 14px; color: var(--n-text-color); line-height: 1.6;">
          <n-icon color="var(--accent-success)" style="transform: translateY(2px); margin-right: 4px;"><Info /></n-icon>
          为每项测量填写结果路径和约束条件。分类输出无需填写路径。只有读数完整、满足约束且已保存的样本才用于微调。没有有效样本时，任务会报告失败并保留原模型。
        </span>
      </div>

      <n-form label-placement="top" size="small">
        <n-grid :x-gap="24" :cols="2">
          <n-gi>
            <n-form-item label="每代 CST 验证样本数">
              <n-input-number v-model:value="config.online.kSamples" :min="1" :max="config.algo.popSize">
                <template #suffix>个</template>
              </n-input-number>
            </n-form-item>
          </n-gi>
          <n-gi>
            <n-form-item label="稳态起始时间（CST 时间轴原单位）">
              <n-input-number v-model:value="config.online.stableTime" :min="0" :step="1">
              </n-input-number>
            </n-form-item>
          </n-gi>
        </n-grid>

        <p class="text-sub">每代验证 1 个时只取预测最优。少于种群总数且至少验证 2 个时，留 1 个名额随机探索，其余按预测排名选取。选满时全部验证。</p>
        <n-divider dashed>指标约束矩阵 (CST Reality Check)</n-divider>

        <n-scrollbar style="max-height: 50vh; padding-right: 12px;">
          
          <div v-if="config.online.targetsList.length === 0" style="padding: 40px 0; display: flex; justify-content: center;">
            <n-empty description="请先在主界面加载神经网络模型，这里将自动生成对应的物理指标约束项" />
          </div>

          <div
            v-for="(target, index) in config.online.targetsList"
            :key="target.name"
            class="validation-target-card"
          >
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
            <div style="font-size: 14px; font-weight: bold; color: var(--accent-success); display: flex; align-items: center; gap: 6px;">
              <n-icon><Target /></n-icon> 提取目标: {{ target.display }}
            </div>
            <div style="display: flex; align-items: center; gap: 12px; width: 260px;">
               <span style="font-size: 13px; color: var(--n-text-color-3); white-space: nowrap; flex-shrink: 0;">独立验证权重:</span>
               <n-slider v-model:value="target.weight" :step="5" :min="0" :max="100" style="flex: 1;" />
               <span style="color: var(--accent-success); font-weight: bold; font-size: 14px; width: 45px; text-align: right; white-space: nowrap; flex-shrink: 0;">{{ target.weight }}%</span>
            </div>
          </div>

            <n-grid :x-gap="16" :y-gap="14" :cols="2" style="margin-bottom: 16px">
              <n-gi :span="2">
                <n-input-group>
                  <n-input-group-label>路径</n-input-group-label>
                  <n-input v-model:value="target.path" placeholder="CST 结果树路径 (例如: Tables\1D Results\EFF)" />
                </n-input-group>
              </n-gi>

              <n-gi>
                <n-input-group>
                  <n-input-group-label>优化模式</n-input-group-label>
                  <n-select
                    :value="target.mode"
                    @update:value="(val) => handleOnlineTargetModeChange(target, val)"
                    :options="[
                      { label: '最大化 (Maximize)', value: 'maximize' },
                      { label: '最小化 (Minimize)', value: 'minimize' },
                      { label: '逼近定值 (Target)', value: 'target' },
                    ]"
                  />
                </n-input-group>
              </n-gi>
              <n-gi>
                <n-input-group>
                  <n-input-group-label>提取规则</n-input-group-label>
                  <div v-if="target.mode === 'target'" class="fixed-extract-rule">
                    寻找最大主峰（默认）
                  </div>
                  <n-select
                    v-else
                    v-model:value="target.extractMethod"
                    :options="[
                      { label: '稳态后求均值', value: 'time_mean' },
                      { label: '读取单值标量', value: '0d_scalar' },
                    ]"
                  />
                </n-input-group>
              </n-gi>
            </n-grid>

            <div
              class="validation-soft-panel"
            >
              <div style="font-size: 14px; font-weight: bold; color: var(--accent-success); margin-bottom: 12px;">
                柔性归一化与基准设定
              </div>
              <n-grid :x-gap="20" :cols="2">
                <n-gi>
                  <n-input-number v-model:value="target.reference_scale" :step="1">
                    <template #prefix><span class="text-sub" style="font-size: 14px">基准尺 (Scale)</span></template>
                  </n-input-number>
                </n-gi>
                <n-gi>
                   <n-select
                      v-model:value="target.multiplier"
                      filterable
                      tag
                      :options="[
                        { label: '保持原值 (× 1.0)', value: 1.0 },
                        { label: 'W → MW (× 1e-6)', value: 1e-6 },
                        { label: '小数 → % (× 100)', value: 100.0 },
                      ]"
                      placeholder="量纲乘数 (如: 0.5 或 1e-3)"
                    />
                </n-gi>
              </n-grid>

              <n-grid
                v-if="target.mode === 'target'"
                :x-gap="20"
                :cols="2"
                style="margin-top: 12px"
              >
                <n-gi>
                  <n-input-number v-model:value="target.target_val">
                    <template #prefix><span class="text-sub" style="font-size: 14px">靶心值 (Target)</span></template>
                  </n-input-number>
                </n-gi>
                <n-gi>
                  <n-input-number v-model:value="target.tolerance" :step="0.01">
                    <template #prefix><span class="text-sub" style="font-size: 14px">完美容差 ±</span></template>
                  </n-input-number>
                </n-gi>
              </n-grid>
            </div>

            <div
              class="validation-hard-panel"
            >
              <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;">
                <span style="font-size: 14px; font-weight: bold; color: var(--accent-amber);">刚性拦截 (触发即判为死区解)</span>
                <n-switch v-model:value="target.constraints.enable" />
              </div>

              <div v-if="target.constraints.enable" class="hard-constraint-grid">
                <template v-if="target.mode !== 'target'">
                  <div class="hard-constraint-cell">
                    <n-input-number v-model:value="target.constraints.min" placeholder="无" style="width: 100%">
                      <template #prefix><span class="text-sub" style="font-size: 14px">下限 (Min)</span></template>
                    </n-input-number>
                  </div>
                  <div class="hard-constraint-cell">
                    <n-input-number v-model:value="target.constraints.max" placeholder="无" style="width: 100%">
                      <template #prefix><span class="text-sub" style="font-size: 14px">上限 (Max)</span></template>
                    </n-input-number>
                  </div>
                </template>
                <div v-else class="hard-constraint-cell">
                  <n-input-number v-model:value="target.constraints.max_diff" placeholder="无" style="width: 100%">
                    <template #prefix><span class="text-sub" style="font-size: 14px">最大偏离容差 (Max Diff ±)</span></template>
                  </n-input-number>
                </div>

                <div v-if="target.extractMethod === 'time_mean'" class="hard-constraint-cell">
                  <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px;">
                    <span class="text-sub" style="font-size: 14px">波动容差模式</span>
                    <SegmentedToggle
                      v-model="target.constraints.fluc_type"
                      :options="FLUC_TYPE_OPTIONS"
                      size="small"
                      aria-label="波动容差模式"
                    />
                  </div>
                  <n-input-number v-model:value="target.constraints.max_fluc" placeholder="无(默认不限)" style="width: 100%">
                    <template #prefix>
                      <span class="text-sub" style="font-size: 14px">
                        {{ target.constraints.fluc_type === 'relative' ? '最大波动 (±%)' : '最大波动 (绝对值)' }}
                      </span>
                    </template>
                  </n-input-number>
                </div>
                <div v-if="target.extractMethod === 'freq_peak'" class="hard-constraint-cell">
                  <n-input-number v-model:value="target.constraints.max_side_ratio" placeholder="无(默认10%)" style="width: 100%">
                    <template #prefix><span class="text-sub" style="font-size: 14px">带外峰值幅度比 (%)</span></template>
                  </n-input-number>
                </div>
              </div>
            </div>
          </div>
        </n-scrollbar>
      </n-form>
      
      <template #action>
        <div style="display: flex; justify-content: flex-end; width: 100%;">
          <n-button type="primary" size="large" @click="showOnlineConfigModal = false">
            确认并收起
          </n-button>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<script setup>
import {
  ref,
  reactive,
  computed,
  onMounted,
  onUnmounted,
  nextTick,
  watch,
  inject,
} from "vue";
import { useMessage, useDialog } from "naive-ui";
import { browseFile, isTauriDesktop, onCstFileDropped } from "../utils/desktopBridge";
import SegmentedToggle from "../components/SegmentedToggle.vue";

const ADAPTIVE_MUT_OPTIONS = [
  { label: "自适应阶段", value: true },
  { label: "固定变异率", value: false },
];
const FLUC_TYPE_OPTIONS = [
  { label: "绝对值", value: "absolute" },
  { label: "相对 %", value: "relative" },
];
import {
  BrainCircuit,
  Activity,
  Network,
  Settings2,
  Play,
  StopCircle,
  Box,
  BarChart2,
  ScatterChart,
  Trash2,
  Cpu,
  Target,
  Repeat,
  Grid,
  Maximize,
  Info,
  FolderOpen,
  HelpCircle,
} from "lucide-vue-next";
import * as echarts from "echarts";
import "echarts-gl";
import { CHART_THEME } from "../chartTheme";
const predictionResults = ref({});
const message = useMessage();
const dialog = useDialog();
const isDarkMode = inject("globalTheme", ref(true));
const islandState = inject("islandState");
const currentModelMeta = ref({
  targetFreq: null,
  freqSpan: 0.2, // 仪表盘左右显示的跨度 (±0.2)
  safeZone: 0.05, // 绿色的合格安全区 (±0.05)
  powerMax: 1000, // 功率表盘的初始最大刻度
});
const freqStatusClass = ref("text-neon-white");
const freqDeltaText = ref("");
// ================= 状态数据 =================
const modelRegistry = ref({});
const modelsLoading = ref(true);
const modelListError = ref("");
const currentModelConfig = ref(null);

const modelOptions = computed(() => {
  return Object.keys(modelRegistry.value).map((key) => ({
    label: modelRegistry.value[key].display_name || key,
    value: key,
  }));
});

// 新代码
const getTooltipStyle = () => ({
  backgroundColor: isDarkMode.value
    ? "rgba(15, 23, 42, 0.45)"
    : "rgba(255, 255, 255, 0.60)",
  borderColor: isDarkMode.value
    ? "rgba(255, 255, 255, 0.2)"
    : "rgba(0, 0, 0, 0.1)",
  borderWidth: 1,
  padding: 12,
  textStyle: { color: isDarkMode.value ? "#e2e8f0" : "#333333", fontSize: 13 },
  extraCssText:
    "backdrop-filter: blur(14px) !important; -webkit-backdrop-filter: blur(14px) !important; box-shadow: 0 8px 32px rgba(0, 0, 0, 0.15) !important; border-radius: 10px !important;",
});

const isRunning = ref(false);
const currentTaskId = ref(null);
const showOnlineConfigModal = ref(false);
const isModelLoaded = ref(false);
const currentModelKey = ref(null);
const modelSwitching = ref(false);
const torchAddonAvailable = ref(null);
const torchAddonInstalled = ref(true);
const API_BASE = "/api";
const WS_PROTOCOL = window.location.protocol === "https:" ? "wss" : "ws";
const WS_BASE = `${WS_PROTOCOL}://${window.location.host}/api/nn/ws`;
const onlineLogs = ref([]);
const modalFrostedStyle = computed(() => ({
  width: '850px',
  maxWidth: '95vw',
  backgroundColor: 'var(--surface-overlay)',
  backdropFilter: 'blur(20px) saturate(150%)',
  WebkitBackdropFilter: 'blur(20px) saturate(150%)',
  border: 'none',
  boxShadow: 'var(--shadow-overlay)',
  borderRadius: '16px',
}));

const handleOnlineTargetModeChange = (target, mode) => {
  target.mode = mode;
  if (mode === "target") {
    target.extractMethod = "freq_peak";
  } else if (!["time_mean", "0d_scalar"].includes(target.extractMethod)) {
    target.extractMethod = "time_mean";
  }
};

const browseOnlineCstPath = async () => {
  try {
    const payload = isTauriDesktop()
      ? await browseFile({ title: "选择 CST 工程文件", extensions: [".cst"] })
      : await fetch(`${API_BASE}/browse_cst`).then((r) => r.json());
    if (payload?.status === "success" && payload.path) {
      config.online.cstPath = payload.path;
      message.success("已填入 CST 工程路径");
    }
  } catch {
    message.error("无法打开文件选择框");
  }
};


const maskFrostedStyle = computed(() => ({
  backgroundColor: isDarkMode.value ? 'rgba(0, 0, 0, 0.45)' : 'rgba(0, 0, 0, 0.25)',
  backdropFilter: 'blur(6px)',
  WebkitBackdropFilter: 'blur(6px)'
}));
const config = reactive({
  plotTargets: null,
  online: {
    enable: false,
    kSamples: 5,
    cstPath: "",
    targetsList: [],
    taskName: "",
    stableTime: 20.0,
  },
  algo: {
    popSize: 20,
    nGen: 20,
    pc: 0.7,
    pm: 0.2,
    targetFreq: null,
    weights: {},
    useAdaptiveMut: true,
    mutPhases: [0.5, 0.7],
  },
});
const onlineTarget = name => config.online.targetsList.find(t => t.name === name);
const setWeight = (name, value) => {
  if (config.online.enable) {
    const t = onlineTarget(name);
    if (t) t.weight = value;
  } else config.algo.weights[name] = value;
};
const currentParams = ref([]);
const scanX = ref(null);
const scanY = ref(null);
const scanZ = ref(null);
const selectedParallelInputs = ref([]);
const selectedParallelOutputs = ref(["primary", "secondary"]);
watch(
  () => currentParams.value,
  (newVal) => {
    if (newVal.length > 0 && (!selectedParallelInputs.value.length ||
        selectedParallelInputs.value.some(name => !newVal.some(p => p.cstName === name)))) {
      selectedParallelInputs.value = newVal.slice(0, 4).map((p) => p.cstName);
    }
  },
  { immediate: true },
);

const scatterX = ref("Gen");
const scatterY = ref("Efficiency");

// 动态生成下拉选项：所有模型输出头 + "代数(Gen)"

// 动态重绘散点图函数
const updateScatterChart = () => {
  if (!paretoChart) return;

  const xOption = scatterAxisOptions.value.find(
    (o) => o.value === scatterX.value,
  );
  const yOption = scatterAxisOptions.value.find(
    (o) => o.value === scatterY.value,
  );
  const xName = xOption ? xOption.label : scatterX.value;
  const yName = yOption ? yOption.label : scatterY.value;
  const xConf = outputOptions.value.find((o) => o.value === scatterX.value);
  const yConf = outputOptions.value.find((o) => o.value === scatterY.value);
  const xScale = xConf?.chartScale ?? 1;
  const yScale = yConf?.chartScale ?? 1;

  // 将后端传来的对象数组，映射成 ECharts 需要的二维数组
  const plotData = paretoData.filter(d =>
    Number.isFinite(d[scatterX.value]) && Number.isFinite(d[scatterY.value])
  ).map((d) => {
    let xVal = d[scatterX.value];
    let yVal = d[scatterY.value];

    // 根据配置自动缩放 (避开 Gen 轴)
    if (scatterX.value !== "Gen") xVal = xVal * xScale;
    if (scatterY.value !== "Gen") yVal = yVal * yScale;

    // 如果 X 轴是代数(Gen)，加一点横向随机抖动防止点重叠成一条竖线
    if (scatterX.value === "Gen") xVal += (Math.random() - 0.5) * 0.5;

    // 数组格式: [X, Y, Gen] (第三个参数留给 VisualMap 做颜色深浅映射)
    return [xVal, yVal, d.Gen];
  });

  paretoChart.setOption({
    xAxis: { name: xName },
    yAxis: { name: yName },
    series: [{ data: plotData }],
  });
};

const updateBoxplotChart = () => {
  if (!boxplotChart || !boxplotTarget.value) return;

  const targetKey = boxplotTarget.value;
  const opt = outputOptions.value.find((o) => o.value === targetKey);
  const yName = opt ? opt.label : targetKey;
  const scale = opt?.chartScale ?? 1;

  // 1. 从存满字典的 boxplotData 中，提取用户当前选中指标的历代数据，并执行缩放 (如 W 转 MW)
  const seriesData = boxplotData.map(({ values }) => {
    const rawBox = values[targetKey];
    if (!rawBox) return "-";
    return rawBox.map((val) => val * scale);
  });

  const xAxisData = boxplotData.map(row => `G${row.gen}`);

  // 2. 特例判断：如果当前看的是频率(Frequency)，画一条耀眼的绿色目标基准线
  let markLineOpt = null;
  const targetVal = config.plotTargets || config.online.enable
    ? (config.plotTargets ?? config.online.targetsList).find(t => t.name === targetKey && t.mode === "target")?.target_val
    : config.algo.targetFreq;
  if (/freq|频率/i.test(targetKey) && Number.isFinite(targetVal)) {
    markLineOpt = {
      symbol: ["none", "none"],
      data: [
        {
          yAxis: targetVal * scale,
          name: "Target",
          lineStyle: { color: "#22a87a", type: "dashed", width: 2 },
          label: {
            show: true,
            position: "end",
            formatter: `靶心 ${targetVal * scale} ${frequencyUnit.value}`,
            color: "#22a87a",
          },
        },
      ],
    };
  }

  // 3. 注入配置，ECharts 会自动处理动画过渡
  boxplotChart.setOption({
    xAxis: { data: xAxisData },
    yAxis: { name: yName },
    series: [
      {
        data: seriesData,
        markLine: markLineOpt, 
      },
    ],
  });
};

// 动态解析 JSON，生成 Z 轴下拉框的选项
const optimizableTargets = computed(() => {
  if (!currentModelConfig.value?.outputs) return [];
  return currentModelConfig.value.outputs.filter((out) => {
    const name = out.name.toLowerCase();
    return out.type !== "classification" && !name.includes("logit") && !name.includes("class");
  });
});

// 2. 动态生成 Z 轴下拉框的选项（满足 n-select 需要的 label 和 value 格式）
const outputOptions = computed(() => {
  if (!currentModelConfig.value?.outputs) return [];
  // 先映射出原始索引，再过滤，保证索引的绝对正确
  return currentModelConfig.value.outputs
    .map((out, originalIndex) => ({ out, originalIndex }))
    .filter(
      ({ out }) =>
        out.type !== "classification" &&
        !out.name.toLowerCase().includes("logit") &&
        !out.name.toLowerCase().includes("class"),
    )
    .map(({ out, originalIndex }) => {
      // 直接推演输出原始单位，演化监控已经乘过目标的量纲系数。
      const target = (config.plotTargets ?? config.online.targetsList).find(t => t.name === out.name);
      const legacyPercent = out.name === "Efficiency" && out.display?.includes("%") && !out.unit;
      const displayScale = out.scale_factor ?? (legacyPercent ? 100 : 1);
      return {
        label: out.display || out.name,
        value: out.name,
        model_index: out.model_index ?? out.index ?? originalIndex,
        needs_inverse: out.needs_inverse,
        scale_factor: out.scale_factor,
        chartScale: displayScale / (Number(target?.multiplier) || 1),
      };
    });
});

const scaleParallelRow = row => {
  const copy = row.slice();
  const first = outputOptions.value[0], second = outputOptions.value[1] || first;
  if (first && row.length >= 2) {
    copy[copy.length-2] *= second.chartScale;
    copy[copy.length-1] *= first.chartScale;
  }
  return copy;
};
const scatterAxisOptions = computed(() => {
  const opts = [{ label: "代数 (Gen)", value: "Gen" }];
  outputOptions.value.forEach((o) => {
    opts.push({ label: o.label, value: o.value }); // 例如: value: 'Power', label: '功率(W)'
  });
  return opts;
});

// 当模型加载完成后，自动分配合理的初始 X 和 Y


// 3. 判断是否包含需要靶向逼近的指标（比如频率）
const hasFrequencyTarget = computed(() => {
  return optimizableTargets.value.some(out => /freq|频率/i.test(out.name));
});
const frequencyUnit = computed(() => {
  const out = optimizableTargets.value.find(item => /freq|频率/i.test(item.name));
  return out?.unit || out?.display?.match(/[kMGT]?Hz/i)?.[0] || "";
});
const frequencyDisplayScale = computed(() =>
  outputOptions.value.find(item => /freq|频率/i.test(item.value))?.chartScale ?? 1);
const efficiencyDisplayScale = computed(() =>
  outputOptions.value.find(item => /efficiency|效率/i.test(item.value))?.chartScale ?? 1);
const paramOptions = computed(() =>
  currentParams.value.map((p) => ({ label: p.name, value: p.cstName })),
);

const parallelOutputOptions = computed(() => {
  const outputs = optimizableTargets.value;
  const primaryDisplay = outputs[0]?.display || "首要目标";
  const secondaryDisplay = outputs.length > 1 ? outputs[1].display : "";
  const opts = [{ label: primaryDisplay, value: "primary" }];
  if (secondaryDisplay)
    opts.push({ label: secondaryDisplay, value: "secondary" });
  return opts;
});

// 根据用户的勾选，动态重绘平行坐标系的轴
const updateParallelChartAxes = () => {
  if (!parallelChart) return;
  const tc = getThemeColor();
  const gc = getGridColor();
  const parallelAxes = [];

  // 1. 添加选中的输入参数轴
  selectedParallelInputs.value.forEach((cstName) => {
    // 通过 dim 完美映射到数组的真实索引位置
    const dimIndex = currentParams.value.findIndex(
      (p) => p.cstName === cstName,
    );
    if (dimIndex !== -1) {
      parallelAxes.push({
        dim: dimIndex,
        name: currentParams.value[dimIndex].name,
        type: "value",
        nameTextStyle: { color: tc },
        axisLine: { lineStyle: { color: gc } },
        axisLabel: { color: tc, formatter: axisFormatter },
      });
    }
  });

  // 2. 添加选中的输出目标轴
  const nParams = currentParams.value.length;
  const outputs = optimizableTargets.value;
  const primaryDisplay = outputs[0]?.display || "首要目标";
  const secondaryDisplay = outputs.length > 1 ? outputs[1].display : "";

  // 后端传来的数组最后两位固定是: [..., secondaryValue, primaryValue]
  if (selectedParallelOutputs.value.includes("secondary") && secondaryDisplay) {
    parallelAxes.push({
      dim: nParams,
      name: secondaryDisplay,
      type: "value",
      nameTextStyle: { color: tc },
      axisLine: { lineStyle: { color: gc } },
      axisLabel: { color: tc, formatter: axisFormatter },
    });
  }
  if (selectedParallelOutputs.value.includes("primary")) {
    parallelAxes.push({
      dim: nParams + 1,
      name: primaryDisplay,
      type: "value",
      nameTextStyle: { color: tc },
      axisLine: { lineStyle: { color: gc } },
      axisLabel: { color: tc, formatter: axisFormatter },
    });
  }

  const currentData = parallelChart.getOption()?.series?.[0]?.data || [];

  parallelChart.setOption(
    {
      backgroundColor: "transparent",
      tooltip: { ...getTooltipStyle() },
      parallelAxis: parallelAxes, 
      parallel: {
        left: "5%",
        right: "8%",
        bottom: "15%",
        top: "20%",
        parallelAxisDefault: {
          type: "value",
          nameTextStyle: { color: tc },
          axisLine: { lineStyle: { color: gc } },
          axisLabel: { color: tc, formatter: axisFormatter },
        },
      },
      series: [
        {
          name: "个体",
          type: "parallel",
          lineStyle: { width: 2, opacity: 0.2 },
          data: currentData,
          emphasis: {
            lineStyle: { width: 3.5, opacity: 1, color: "#22a87a" },
          },
        },
      ],
    },
    true,
  );
};

// 演化数据
const currentGen = ref(0);
const bestGlobalMetrics = ref({ power: null, eff: null, freq: null });
const parallelData = []; // 平行坐标系数据
const paretoData = []; // 帕累托散点数据
const boxplotData = []; // 箱线图数据 (现在存储的是包含多个指标的字典数组)
const replayNotice = ref("");
const onlineLossData = reactive({ gen: [], loss: [], error: [], note: "" });
const gradientHint = ref("");
const errorNote = row => {
  const heads = Object.entries(row?.absolute_errors || {});
  if (!heads.length) return "";
  return "第 " + row.gen_index + " 代 · " + (row.error == null ? "相对误差无法计算" : "计入误差的输出 " + row.error_heads + " 项")
    + " · 平均绝对误差 " + heads.map(([k,v]) => k + " " + Number(v.toPrecision(4))).join("，");
};
const boxplotTarget = ref(null); // 箱线图当前选中的下拉目标
const localShapTarget = ref(null);

watch(
  () => outputOptions.value,
  async (newVal) => {
    await nextTick(); 

    if (newVal && newVal.length > 0) {
      // 1. 负责散点图 (Scatter) 的 X/Y 轴默认值分配
      const isScatterXValid = scatterX.value === "Gen" || newVal.some((o) => o.value === scatterX.value);
      const isScatterYValid = newVal.some((o) => o.value === scatterY.value);

      if (!isScatterXValid || !isScatterYValid) {
        if (newVal.length >= 2) {
          scatterX.value = newVal[1].value;
          scatterY.value = newVal[0].value;
        } else {
          scatterX.value = "Gen";
          scatterY.value = newVal[0].value;
        }
      }

      // 2. 负责箱线图 (Boxplot) 和局部 SHAP 瀑布图默认选中第一个
      const isBoxplotValid = newVal.some((o) => o.value === boxplotTarget.value);
      const isShapValid = newVal.some((o) => o.value === localShapTarget.value);

      if (!isBoxplotValid) {
        boxplotTarget.value = newVal[0].value;
      }
      if (!isShapValid) {
        localShapTarget.value = newVal[0].value;
      }
    } else {
      // 安全清空
      boxplotTarget.value = null;
      localShapTarget.value = null;
    }
  },
  { immediate: true }
);
let wsClient = null;
let reconnectTimer = null;
let isPageUnmounting = false;
// 预测数据

// 确保整个文件里下面这行代码只出现一次！
const activeTab = ref("inverse");

watch(activeTab, (newVal) => {
  // 因为 Naive UI 的 Tabs 有动画，延迟 300ms 等动画结束、容器彻底展开后再 resize
  setTimeout(() => {
    if (newVal === "forward") {
      if (gaugeChart) gaugeChart.resize();
      if (surfaceChart) surfaceChart.resize();
    } else {
      if (parallelChart) parallelChart.resize();
      if (paretoChart) paretoChart.resize();
      if (boxplotChart) boxplotChart.resize();
    }
  }, 300);
});
// 图表 Refs 和 实例
const parallelChartRef = ref(null);
const paretoChartRef = ref(null);
const boxplotChartRef = ref(null);
const surfaceChartRef = ref(null);
const gaugeChartRef = ref(null);
const globalImportanceChartRef = ref(null);
const shapWaterfallChartRef = ref(null);
const correlationHeatmapRef = ref(null);
const onlineLossChartRef = ref(null); // 新增图表 Ref
let parallelChart,
  paretoChart,
  boxplotChart,
  surfaceChart,
  gaugeChart,
  globalImportanceChart,
  shapWaterfallChart,
  correlationHeatmapChart,
  onlineLossChart; // 新增实例

// ================= 基础逻辑 =================
const getThemeColor = () =>
  isDarkMode.value ? "rgba(255, 255, 255, 0.65)" : "rgba(0, 0, 0, 0.65)";
const getGridColor = () =>
  isDarkMode.value ? "rgba(255, 255, 255, 0.04)" : "rgba(0, 0, 0, 0.08)";
const renderGlobalShap = (realData) => {
  if (!globalImportanceChartRef.value) return;
  if (!globalImportanceChart)
    globalImportanceChart = echarts.init(globalImportanceChartRef.value, CHART_THEME);
  const params = currentParams.value.map((p) => p.name).reverse();

  gradientHint.value = realData?.length && realData.every(x=>x===0) ? "本次采样没有可分辨的梯度。" : "";
  const data = realData ? [...realData].reverse() : [];

  globalImportanceChart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      valueFormatter: (val) => parseFloat(val).toFixed(2) + "%",
      ...getTooltipStyle(),
    },
    grid: { top: 10, right: 40, bottom: 20, left: 90 }, 
    xAxis: {
      type: "value",
      max: 100,
      axisLabel: { color: getThemeColor(), formatter: "{value}%" },
      splitLine: { lineStyle: { color: getGridColor() } },
    },
    yAxis: {
      type: "category",
      data: params,
      axisLabel: {
        color: getThemeColor(),
        fontSize: 11,
        width: 80,
        overflow: "truncate",
      },
    },
    series: [
      {
        name: "平均绝对梯度占比",
        type: "bar",
        data: data,
        label: {
          show: true,
          position: "right",
          formatter: (p) => parseFloat(p.value).toFixed(2) + "%",
          color: getThemeColor(),
          fontSize: 10,
        },
        itemStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
            { offset: 0, color: "#313695" },
            { offset: 1, color: "#3b82f6" },
          ]),
          borderRadius: [0, 4, 4, 0],
        },
      },
    ],
  });
};

// 2. 渲染局部参数贡献瀑布图 (Local SHAP)
const renderLocalShap = (realShap) => {
  if (!shapWaterfallChartRef.value) return;
  if (!shapWaterfallChart)
    shapWaterfallChart = echarts.init(shapWaterfallChartRef.value, CHART_THEME);
  const params = currentParams.value.map((p) => p.name).reverse();

  // 正常接收参数后，这里就不会报 undefined 错误了
  const data = realShap ? [...realShap].reverse() : [];

  shapWaterfallChart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      ...getTooltipStyle(),
    }, 
    grid: { top: 20, right: 30, bottom: 20, left: 70 },
    xAxis: {
      type: "value",
      axisLabel: { color: getThemeColor() },
      splitLine: { lineStyle: { color: getGridColor() } },
    },
    yAxis: {
      type: "category",
      data: params,
      axisLabel: {
        color: getThemeColor(),
        fontSize: 11,
        width: 60,
        overflow: "truncate",
      },
    },
    series: [
      {
        name: "带符号的梯度占比（%）",
        type: "bar",
        data: data.map((v) => ({
          value: v,
          itemStyle: { color: v > 0 ? "#ef4444" : "#22a87a", borderRadius: 2 },
        })),
        label: {
          show: true,
          position: "inside",
          formatter: "{c}",
          color: "#fff",
          fontSize: 10,
        },
      },
    ],
  });
};

// 热力图的行列是“输入参数 + 模型的输出头”，顺序和后端 engine/nn_service.py 里 all_cols 相同。
// 后端带了列名就用它的；老后端没带时按同样的顺序在前端拼一个，输出头换成界面上的显示名
const heatmapColumns = (cols) => {
  const params = currentParams.value.map((p) => p.name);
  const heads = outputOptions.value.map((o) => o.value);
  const names = Array.isArray(cols) && cols.length ? cols : [...params, ...heads];
  const shown = new Map(outputOptions.value.map((o) => [o.value, o.label]));
  return names.map((name) => shown.get(name) || name);
};

// 3. 渲染相关性热力图 (Pearson)
const renderCorrelationHeatmap = (realData, cols) => {
  if (!correlationHeatmapRef.value) return;
  if (!correlationHeatmapChart)
    correlationHeatmapChart = echarts.init(correlationHeatmapRef.value, CHART_THEME);
  const labels = heatmapColumns(cols);

  correlationHeatmapChart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      position: "top",
      formatter: (p) =>
        `${labels[p.data[0]]} & ${labels[p.data[1]]}<br/>相关性: ${p.data[2]}`,
      ...getTooltipStyle(),
    },
    grid: { top: 20, right: 30, bottom: 86, left: 104 },
    xAxis: {
      type: "category",
      data: labels,
      axisLabel: {
        color: getThemeColor(),
        interval: 0,
        rotate: 45,
        fontSize: 10,
      },
      splitArea: { show: true },
    },
    yAxis: {
      type: "category",
      data: labels,
      axisLabel: { color: getThemeColor(), fontSize: 10 },
      splitArea: { show: true },
    },
    visualMap: {
      show: false,
      min: -1,
      max: 1,
      inRange: { color: ["#313695", "#e0f3f8", "#a50026"] },
    },
    series: [
      {
        type: "heatmap",
        data: realData || [], 
        label: { show: true, fontSize: 11, color: "#000", fontWeight: "bold" },
        itemStyle: { borderColor: getGridColor(), borderWidth: 1 },
      },
    ],
  });
};

const fetchModelsList = async () => {
  modelsLoading.value = true;
  modelListError.value = "";
  try {
    const res = await fetch(`${API_BASE}/nn/models_list`);
    const data = await res.json();
    if (res.ok && Array.isArray(data.models)) {
      if (typeof data.torch_available === "boolean") {
        torchAddonAvailable.value = data.torch_available;
      }
      if (typeof data.torch_installed === "boolean") {
        torchAddonInstalled.value = data.torch_installed;
      }
      const registry = {};
      data.models.forEach((model) => {
        registry[model.model_id] = model;
      });
      modelRegistry.value = registry;
    } else {
      throw new Error(data.detail || "无法读取模型列表。");
    }
  } catch (error) {
    modelListError.value = "无法读取模型列表，请检查后台连接后重试。";
    if (isModelLoaded.value) message.error(modelListError.value);
  } finally {
    modelsLoading.value = false;
  }
};

// 确保在页面加载时调用
onMounted(async () => {
  window.addEventListener("resize", handleResize);
  fetchHistoryTasks();
  await fetchModelsList();

  try {
    const resTask = await fetch(`${API_BASE}/get_running_task`);
    const taskData = await resTask.json();
    
    if (resTask.ok && taskData.status === "success") {
      const activeTaskId = taskData.task_id;

      if (activeTaskId?.startsWith("nn_") && !isPageUnmounting) {
        dialog.info({
          title: "发现运行中的后台演化任务",
          content: `检测到任务 [${activeTaskId}] 正在后台运行，是否接管监控台？`,
          positiveText: "接管监控台",
          negativeText: "强制终止",
          onPositiveClick: () => attachRunningTask(activeTaskId),
          onNegativeClick: async () => {
            try {
              const res = await fetch(`${API_BASE}/stop_optimization/${activeTaskId}`, { method: "POST" });
              const result = await res.json();
              if (!res.ok || result.status !== "success") throw new Error(result.message || result.detail || "终止请求失败");
              message.info(result.message || "终止指令已发送");
            } catch (err) {
              message.error(err.message);
            }
          },
        });
      }
    }
  } catch (err) {
    console.error("检查后台任务失败:", err);
  }
});

const applyModelConfig = (configObj) => {
  if (currentModelConfig.value && currentModelConfig.value.model_id !== configObj.model_id) {
    config.online.cstPath = "";
  }
  currentModelConfig.value = configObj; // 存入全局，供图表和预测使用

  config.algo.weights = {}; // 清空上一个模型的权重

  const frequency = Number(configObj.meta?.target_freq);
  config.algo.targetFreq = Number.isFinite(frequency) && frequency > 0 ? frequency : null;

  // 分类标签由校验状态决定，不能作为需要填写测量路径的回归输出。
  const optTargets = configObj.outputs.filter(out =>
    out.type !== "classification" && !/logit|class/i.test(out.name)
  );
  const defaultWeight = Math.floor(100 / (optTargets.length || 1));

  config.online.targetsList = optTargets.map((out) => {
    const isFreq = /freq|频率/i.test(out.name);
    const legacyEfficiency = out.name === "Efficiency" && out.display?.includes("%") &&
      out.scale_factor == null && !out.unit;

    return {
      name: out.name,
      display: out.display,
      path: "",
      mode: isFreq ? "target" : "maximize",
      extractMethod: isFreq ? "freq_peak" : "time_mean",
      multiplier: legacyEfficiency ? 100 : 1,
      reference_scale: isFreq ? (config.algo.targetFreq ?? 1) : 100.0,
      target_val: isFreq ? config.algo.targetFreq : 0.0,
      tolerance: isFreq ? 0.05 : 0.0,
      weight: defaultWeight,
      constraints: {
        enable: true,
        fluc_type: 'relative',
        min: null,
        max: null,
        max_diff: isFreq ? 0.5 : null,
        max_fluc: null,
        max_side_ratio: null
      },
    };
  });

  if (optTargets.length > 0) {
    const avg = Math.floor(100 / optTargets.length);
    optTargets.forEach((out, i) => {
      config.algo.weights[out.name] =
        i === optTargets.length - 1
          ? 100 - avg * (optTargets.length - 1)
          : avg;
    });
  }

  currentParams.value = configObj.input_features.map((p) => ({
    ...p,
    cstName: p.cst_name || p.name,
    predValue: p.default ?? (p.min + p.max) / 2, // 支持 default 为 0
  }));

  // 更新仪表盘的元数据
  currentModelMeta.value.targetFreq = config.algo.targetFreq;
  currentModelMeta.value.powerMax = configObj.meta?.power_max ?? 1000;

  if (currentParams.value.length >= 2) {
    scanX.value = currentParams.value[0].cstName;
    scanY.value = currentParams.value[1].cstName;
  }

  if (configObj.outputs?.length) {
    scanZ.value = optTargets[0]?.name || null;
  }

  isModelLoaded.value = true;
};

const attachRunningTask = async (taskId) => {
  try {
    const response = await fetch(`${API_BASE}/get_running_task`);
    const active = await response.json();
    if (isPageUnmounting) return;
    if (!response.ok || active.task_id !== taskId) {
      message.warning("任务已结束或当前任务已改变");
      return;
    }
    const model = modelRegistry.value[active.model_id];
    const saved = active.nn_config;
    if (!model || !saved) {
      message.error("无法读取当前任务的模型或配置，请刷新后重试");
      return false;
    }

    currentModelKey.value = active.model_id;
    applyModelConfig(model);
    Object.assign(config.online, saved.online);
    config.plotTargets = JSON.parse(JSON.stringify(saved.online?.targetsList || []));
    config.algo.nGen = saved.n_gen ?? config.algo.nGen;
    config.algo.popSize = saved.pop_size ?? config.algo.popSize;
    config.algo.pc = saved.pc ?? config.algo.pc;
    config.algo.pm = saved.pm ?? config.algo.pm;
    config.algo.targetFreq = saved.target_freq ?? config.algo.targetFreq;
    config.algo.weights = saved.weights ?? config.algo.weights;
    config.algo.useAdaptiveMut = saved.use_adaptive_mut ?? config.algo.useAdaptiveMut;
    config.algo.mutPhases = saved.mut_phases ?? config.algo.mutPhases;
    const bounds = new Map((saved.param_names || []).map((name, i) => [name, saved.bounds?.[i]]));
    for (const param of currentParams.value) {
      const range = bounds.get(param.cstName);
      if (range) [param.min, param.max] = range;
    }

    currentTaskId.value = taskId;
    isRunning.value = true;
    if (islandState) {
      Object.assign(islandState.NeuralNet, {
        isRunning: true, taskId, modelName: model.display_name || active.model_id,
        isOnlineLearning: config.online.enable, filePath: config.online.cstPath,
      });
    }
    await nextTick();
    if (isPageUnmounting || currentTaskId.value !== taskId) return;
    initAllCharts();
    // Archived online samples cover the measured subset, not the live population.
    // Restore the live charts from published generation frames.
    clearAllData();
    if (isPageUnmounting || currentTaskId.value !== taskId) return;
    connectWebSocket(taskId);
    message.success("已接管任务监控");
  } catch (err) {
    if (currentTaskId.value === taskId) resetNeuralRuntime();
    message.error(`接管任务失败: ${err.message}`);
    return false;
  }
};

const loadModel = async () => {
  if (modelSwitching.value) return;
  if (!torchAddonAvailable.value) {
    return message.warning("PyTorch 可选组件未启用或未安装，请先在系统设置中检查组件状态");
  }
  if (!currentModelKey.value) return message.warning("请选择模型！");
  const requestedModel = currentModelKey.value;
  modelSwitching.value = true;
  message.loading("正在从服务器加载模型与预处理张量...");

  try {
    const res = await fetch(`${API_BASE}/nn/load`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_name: requestedModel }),
    });
    const data = await res.json();

    if (res.ok) {
      if (isPageUnmounting) return;
      if (data.manifest) modelRegistry.value[requestedModel] = data.manifest;
      historyRequest?.abort();
      clearAllData();
      invalidatePredictions();
      applyModelConfig(modelRegistry.value[requestedModel]);
      const loaded = currentModelConfig.value;
      message.success(`模型载入完毕: 识别到 ${data.input_dim} 维输入特征`);
      fetch(`${API_BASE}/nn/global_importance`)
        .then((r) => (r.ok ? r.json() : {}))
        .then((imp) => {
          nextTick(() => {
            if (isPageUnmounting || currentModelConfig.value !== loaded) return;
            initAllCharts();
            if (imp?.importance) renderGlobalShap(imp.importance);
            setTimeout(handleResize, 350);
          });
        })
        .catch(() => {
          nextTick(() => {
            if (isPageUnmounting || currentModelConfig.value !== loaded) return;
            initAllCharts();
            setTimeout(handleResize, 350);
          });
        });
    } else {
      message.error(data.detail || "模型加载失败");
    }
  } catch (err) {
    message.error("网络请求失败");
  } finally {
    modelSwitching.value = false;
  }
};

const formatPower = (val) => {
  const out = optimizableTargets.value.find(item => /power|功率/i.test(item.name));
  const scale = outputOptions.value.find(item => item.value === out?.name)?.chartScale ?? 1;
  const num = Number(val) * scale;
  if (!Number.isFinite(num)) return "--";
  const unit = out?.unit || out?.display?.match(/[kMGTmµμn]?W\b/)?.[0] || "";
  if (unit !== "W") return [num.toFixed(2), unit].filter(Boolean).join(" ");
  if (Math.abs(num) >= 1e6) return (num / 1e6).toFixed(2) + " MW";
  if (Math.abs(num) >= 1e3) return (num / 1e3).toFixed(2) + " kW";
  return num.toFixed(2) + " W";
};

const axisFormatter = (value) => {
  if (Math.abs(value) >= 1e6) return (value / 1e6).toFixed(1) + "M";
  if (Math.abs(value) >= 1e3) return (value / 1e3).toFixed(1) + "k";
  return value;
};

const clearParallelBrush = () => {
  if (!parallelChart) return;
  const totalAxes = Math.max(
    6,
    selectedParallelInputs.value.length + selectedParallelOutputs.value.length,
  );
  for (let i = 0; i < totalAxes; i++) {
    parallelChart.dispatchAction({
      type: "axisAreaSelect",
      parallelAxisIndex: i,
      intervals: [],
    });
  }
  message.success("已清除框选过滤");
};

// 2. 全局清空所有图表数据
function invalidatePredictions() {
  predictionResults.value = {};
  freqDeltaText.value = "";
  gradientHint.value = "";
  scanX.value = scanY.value = scanZ.value = null;
  for (const chart of [surfaceChart, shapWaterfallChart, globalImportanceChart, gaugeChart]) chart?.clear();
}
const clearAllData = () => {
  config.plotTargets = null;
  currentGen.value = 0;
  replayNotice.value = "";
  bestGlobalMetrics.value = { power: null, eff: null, freq: null };
  parallelData.length = 0;
  paretoData.length = 0;
  boxplotData.length = 0;

  onlineLossData.gen = [];
  onlineLossData.loss = [];
  onlineLossData.error = [];
  onlineLossData.note = "";

  // 强制向 ECharts 注入空数组，覆盖残留的画面
  if (parallelChart) parallelChart.setOption({ series: [{ data: [] }] });
  if (onlineLossChart)
    onlineLossChart.setOption({ xAxis: { data: [] }, series: [{ data: [] }, { data: [] }] });
  if (paretoChart)
    paretoChart.setOption({
      xAxis: {
        name:
          scatterAxisOptions.value.find((o) => o.value === scatterX.value)
            ?.label || scatterX.value,
      },
      series: [{ data: [] }],
    });
  if (boxplotChart)
    boxplotChart.setOption({ xAxis: { data: [] }, series: [{ data: [] }] });
};

const resetNeuralRuntime = () => {
  if (reconnectTimer) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (wsClient) {
    const activeSocket = wsClient;
    wsClient = null;
    activeSocket.close();
  }
  const taskId = currentTaskId.value;
  isRunning.value = false;
  currentTaskId.value = null;
  if (islandState && islandState.NeuralNet.taskId === taskId) {
    islandState.NeuralNet.isRunning = false;
    islandState.NeuralNet.taskId = null;
    islandState.NeuralNet.progress = 0;
  }
};

const scheduleWebSocketReconnect = (taskId) => {
  if (
    isPageUnmounting ||
    !isRunning.value ||
    currentTaskId.value !== taskId
  ) {
    return;
  }
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  reconnectTimer = window.setTimeout(() => connectWebSocket(taskId), 1500);
};

if (islandState) {
  watch(
    () => islandState.NeuralNet.isRunning,
    (active) => {
      if (!active && isRunning.value && currentTaskId.value) {
        // The service can finish while the old socket is down. Read its final
        // buffered generations and terminal frame before dismissing the monitor.
        connectWebSocket(currentTaskId.value, true);
      }
    },
  );
}

const mergeMonitorLoss = (rows) => {
  const byGen = new Map(rows.map(row => [row.gen_index, row]));
  onlineLossData.gen.forEach((label, i) => {
    const gen = Number(label.slice(1));
    byGen.set(gen, { gen_index: gen, loss: onlineLossData.loss[i], error: onlineLossData.error[i] });
  });
  const ordered = [...byGen.values()].sort((a, b) => a.gen_index - b.gen_index);
  onlineLossData.gen = ordered.map(row => `G${row.gen_index}`);
  onlineLossData.loss = ordered.map(row => row.loss);
  onlineLossData.error = ordered.map(row => row.error);
  if (ordered.at(-1)?.absolute_errors) onlineLossData.note = errorNote(ordered.at(-1));
  if (!onlineLossChart && onlineLossChartRef.value) initOnlineLossChart();
  onlineLossChart?.setOption({
    xAxis: { data: onlineLossData.gen },
    series: [{ data: onlineLossData.loss }, { data: onlineLossData.error }],
  });
};

const restoreMonitorLoss = async (taskId, socket) => {
  try {
    const res = await fetch(`${API_BASE}/tasks/${taskId}/nn_logs`, { signal: AbortSignal.timeout(8000) });
    if (res.status === 404) return;
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const rows = await res.json();
    if (wsClient === socket && currentTaskId.value === taskId && !isPageUnmounting) mergeMonitorLoss(rows);
  } catch (err) {
    if (wsClient === socket && !isPageUnmounting) message.warning(`历史微调日志读取失败：${err.message}`);
  }
};

const connectWebSocket = (taskId, finishing = false) => {
  if (reconnectTimer) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (wsClient) {
    const previousSocket = wsClient;
    wsClient = null;
    previousSocket.close();
  }
  
  const socket = new WebSocket(`${WS_BASE}/monitor/${taskId}?after=${currentGen.value}`);
  wsClient = socket;
  let lossSnapshot;
  if (finishing) {
    reconnectTimer = window.setTimeout(() => {
      if (wsClient === socket && currentTaskId.value === taskId) {
        message.warning("任务已结束，监控连接未返回收尾记录。");
        resetNeuralRuntime();
      }
    }, 12000);
  }

  socket.onopen = () => {
     console.log(`已成功连接数据隧道: ${taskId}`);
     onlineLogs.value.push(`> [SYSTEM] 成功接管数据管道: ${taskId}`);
     if (config.online.enable) lossSnapshot = restoreMonitorLoss(taskId, socket);
  };

  socket.onmessage = async (event) => {
    if (wsClient !== socket || currentTaskId.value !== taskId || isPageUnmounting) return;
    const data = JSON.parse(event.data);
    if (lossSnapshot && (data.type === "error" || data.error || data.status === "stopped" || data.status === "complete")) {
      await lossSnapshot;
      if (wsClient !== socket || currentTaskId.value !== taskId || isPageUnmounting) return;
    }
    if (data.type === "info") {
      if (data.missing_generations) replayNotice.value = data.message;
      onlineLogs.value.push(data.message);
      if (onlineLogs.value.length > 5) onlineLogs.value.shift();
      return;
    }
    if (data.type === "error" || data.error) {
      message.error("演化出错: " + (data.message || data.error));
      resetNeuralRuntime();
      fetchHistoryTasks();
      return;
    }
    if (data.status === "stopped") {
      message.warning(data.message || "演化任务已安全停止");
      resetNeuralRuntime();
      return;
    }
    if (data.status === "complete") {
      message.success("演化完成！");
      resetNeuralRuntime();
      fetchHistoryTasks();
      const previousModel = currentModelConfig.value;
      if (data.model_id) {
        await fetchModelsList();
        const updatedModel = modelRegistry.value[data.model_id];
        if (updatedModel && !isPageUnmounting && !isRunning.value &&
            currentModelConfig.value === previousModel && currentModelKey.value === previousModel?.model_id) {
          currentModelKey.value = data.model_id;
          currentModelConfig.value = updatedModel;
          invalidatePredictions();
          const loaded = currentModelConfig.value;
          fetch(`${API_BASE}/nn/global_importance`).then(r=>r.ok ? r.json() : {}).then(imp=>{
            if (!isPageUnmounting && currentModelConfig.value === loaded && imp.model_id === loaded.model_id && imp.importance)
              renderGlobalShap(imp.importance);
          }).catch(()=>{});
        }
      }
      return;
    }

    if (!Number.isInteger(data.gen) || data.gen <= currentGen.value) return;
    currentGen.value = data.gen;
    if (islandState && islandState.NeuralNet.isRunning) {
      islandState.NeuralNet.progress = Math.round((currentGen.value / config.algo.nGen) * 100);
    }

    if (data.best_global_metrics) bestGlobalMetrics.value = data.best_global_metrics;
    if (parallelChart) parallelChart.setOption({ series: [{ data: data.parallel_data.map(scaleParallelRow) }] });
    
    paretoData.push(...data.pareto_data);
    if (paretoChart) updateScatterChart();

    boxplotData.push({ gen: data.gen, values: data.boxplot_data });
    if (boxplotChart) updateBoxplotChart();

    if (data.heatmap_data) renderCorrelationHeatmap(data.heatmap_data, data.heatmap_cols);

    if (config.online.enable && data.online_metrics) {
      mergeMonitorLoss([{ gen_index: data.gen, ...data.online_metrics }]);
    }
  };

  socket.onclose = () => {
    if (wsClient !== socket || isPageUnmounting) return;
    wsClient = null;
    if (finishing) {
      message.warning("任务已结束，监控连接已关闭。");
      resetNeuralRuntime();
      return;
    }
    if (isRunning.value) {
      message.warning("WebSocket 连接已断开，正在尝试恢复监控");
      scheduleWebSocketReconnect(taskId);
    }
  };

  socket.onerror = (event) => {
    console.error(`神经网络任务 ${taskId} WebSocket 异常`, event);
  };
};
// 模拟演化流式数据生成
const startOptimization = async () => {
  if (!torchAddonAvailable.value) {
    return message.warning("PyTorch 可选组件未启用或未安装，请先在系统设置中开启");
  }
  if (!isModelLoaded.value) return message.warning("请先加载模型！");
  if (!currentParams.value.length) {
    return message.warning("当前模型没有可演化的输入参数！");
  }
  const { popSize, nGen } = config.algo;
  if (![popSize, nGen].every(value => Number.isSafeInteger(value) && value > 0)) {
    return message.warning("种群数量和迭代代数必须为正整数");
  }
  if (currentParams.value.some(p => !Number.isFinite(p.min) || !Number.isFinite(p.max) || p.min > p.max)) {
    return message.warning("请填写有效的输入参数上下限");
  }
  if (config.online.enable) {
    const { kSamples, stableTime, useStableTime = true } = config.online;
    if (!Number.isSafeInteger(kSamples) || kSamples < 1 || kSamples > popSize) {
      return message.warning("每代验证样本数须为正整数且不超过种群数量");
    }
    if (useStableTime && (!Number.isFinite(stableTime) || stableTime < 0)) {
      return message.warning("请按 CST 时间轴原单位填写有效的非负稳态起始时间");
    }
  }
  // 请求使用独立副本。在线面板仍保留原来的提取条件，切回时可以继续编辑。
  const submitted = config.online.targetsList.map(t => {
    const c = { ...t.constraints };
    if (t.extractMethod !== "time_mean") c.max_fluc = null;
    if (t.extractMethod !== "freq_peak") c.max_side_ratio = null;
    if (t.mode !== "target") c.max_diff = null;
    else c.min = c.max = null;
    if (config.online.enable) return { ...t, constraints:c };
    const frequency = /freq|频率/i.test(t.name);
    const out = currentModelConfig.value?.outputs?.find(o=>o.name===t.name);
    const percent = out?.name === "Efficiency" && out.display?.includes("%") && !out.unit && out.scale_factor == null;
    return { name:t.name, mode:frequency ? "target" : "maximize",
      extractMethod:frequency ? "freq_peak" : "time_mean", multiplier:percent ? 100 : 1,
      reference_scale: frequency ? (config.algo.targetFreq || 1) : 100, target_val: frequency ? config.algo.targetFreq : 0,
      weight:config.algo.weights?.[t.name] ?? t.weight ?? 1, constraints:{enable:false} };
  });
  for (const target of submitted) {
    const frequency = ["freq_peak", "time_fft"].includes(target.extractMethod);
    const multiplier = target.multiplier === undefined ? 1 : Number(target.multiplier);
    if (!Number.isFinite(multiplier) || !multiplier || (frequency && multiplier < 0)) {
      return message.warning((target.display || target.name) + (frequency ? " 的频率量纲乘数须为正数" : " 的量纲乘数须为非零有限数"));
    }
    if (target.reference_scale !== undefined && !(Number.isFinite(target.reference_scale) && target.reference_scale > 0)) {
      return message.warning((target.display || target.name) + " 的基准尺须为正数");
    }
    if (target.mode !== "target") continue;
    const value = !config.online.enable && /freq|频率/i.test(target.name)
      ? config.algo.targetFreq : target.target_val;
    if (!Number.isFinite(value) || (frequency && value <= 0)) {
      return message.warning("请填写有效的目标值 " + (target.display || target.name));
    }
  }
  if (config.online.enable && !config.online.cstPath?.trim()) {
    return message.warning("在线学习模式下必须配置 CST 项目路径！");
  }
  if (config.online.enable) {
    const missing = config.online.targetsList.filter(t => !t.path?.trim());
    if (missing.length) {
      return message.warning("请配置在线测量路径：" + missing.map(t => t.display || t.name).join("、"));
    }
  }

  // 1. 初始化界面状态
  historyRequest?.abort();
  isRunning.value = true;
  currentGen.value = 0;
  replayNotice.value = "";
  onlineLossData.gen = [];
  onlineLossData.loss = [];
  onlineLossData.error = [];
  onlineLossData.note = "";
  bestGlobalMetrics.value = { power: null, eff: null, freq: null };
  parallelData.length = 0;
  paretoData.length = 0;
  boxplotData.length = 0;

  // 清空上一次的箱线图
  if (boxplotChart)
    boxplotChart.setOption({ xAxis: { data: [] }, series: [{ data: [] }] });

  message.loading("正在启动反向演化引擎...");

  // 2. 提取配置与物理边界
  const bounds = currentParams.value.map((p) => [p.min, p.max]);

  // 强制同步左右面板的数据，确保后端 The Dreamer 引擎拿到的是用户真实调整的值
  config.plotTargets = JSON.parse(JSON.stringify(submitted));
  const wsConfig = {
    model_id: currentModelConfig.value?.model_id,
    bounds: bounds,
    param_names: currentParams.value.map((p) => p.cstName), 
    pop_size: popSize,
    n_gen: nGen,
    pc: config.algo.pc ?? 0.7,
    pm: config.algo.pm ?? 0.2,
    target_freq: config.algo.targetFreq,
    weights: Object.fromEntries(submitted.map(t=>[t.name,t.weight])),
    use_adaptive_mut: config.algo.useAdaptiveMut,
    mut_phases: config.algo.mutPhases,
    online: { ...config.online, targetsList:submitted },
  };

  onlineLogs.value.push("> [SYSTEM] 正在下发演化配置到独立后台引擎...");
  try {
    const response = await fetch(`${API_BASE}/nn/start_evolve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(wsConfig),
    });
    const data = await response.json();
    if (!response.ok || data.status !== "success") {
      throw new Error(data.detail || data.message || "启动失败");
    }

    currentTaskId.value = data.task_id;
    if (islandState) Object.assign(islandState.NeuralNet, {
      isRunning: true, taskId: data.task_id, progress: 0,
      modelName: currentModelConfig.value?.display_name || data.task_id,
      isOnlineLearning: config.online.enable, filePath: config.online.cstPath,
    });
    connectWebSocket(data.task_id);
    message.success("反向演化引擎已启动");
  } catch (error) {
    message.error(`任务启动失败: ${error.message}`);
    resetNeuralRuntime();
  }
};

// 新代码
const stopOptimization = async () => {
  if (!currentTaskId.value) return;
  message.loading("正在向后台发送急停指令...");
  try {
    const res = await fetch(`${API_BASE}/stop_optimization/${currentTaskId.value}`, { method: 'POST' });
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.status === "success") {
      const statusMessage = data.message || "已提交终止请求";
      message.success(statusMessage);
      onlineLogs.value.push(`> [SYSTEM] ${statusMessage}`);
    } else {
      message.error(data.message || data.detail || "急停指令未被后台接受");
    }
  } catch (e) {
    message.error("急停指令下发失败，请检查后台状态");
  }
};
// ================= 图表初始化区 =================
const initAllCharts = () => {
  const tc = getThemeColor();
  const gc = getGridColor();

  // 安全检查：确保 JSON 配置已加载
  if (!currentModelConfig.value) return;

  const outputs = optimizableTargets.value;
  // 获取首要指标和次要指标（如果没有次要指标，默认用首要指标占位防止报错）
  const primaryDisplay = outputs[0]?.display || "目标 1";
  const secondaryDisplay =
    outputs.length > 1 ? outputs[1].display : primaryDisplay;

  // 1. 平行坐标系 (动态生成坐标轴)
  if (parallelChartRef.value) {
    parallelChart = echarts.init(parallelChartRef.value, CHART_THEME);

    // 仅仅注入底层公共样式、全局边距和数据系列的占位符
    //这里故意不写 visualMap 和 parallelAxis，把它们交给动态函数生成
    parallelChart.setOption(
      {
        backgroundColor: "transparent",
        tooltip: { padding: 10, ...getTooltipStyle() },
        parallel: {
          left: "5%",
          right: "8%",
          bottom: "15%",
          top: "20%",
          // 提取公共的坐标轴文本和线条样式，这样生成的每一根轴都不用重复写样式了
          parallelAxisDefault: {
            type: "value",
            nameTextStyle: { color: tc },
            axisLine: { lineStyle: { color: gc } },
            axisLabel: { color: tc, formatter: axisFormatter },
          },
        },
        series: [
          {
            name: "个体",
            type: "parallel",
            lineStyle: { width: 2, opacity: 0.2 },
            data: [],
          },
        ],
      },
      true,
    );

    //图表架子搭好后，立刻调用动态函数，根据当前的下拉框默认值去生成具体的轴
    updateParallelChartAxes();
  }

  // 2. 帕累托散点
  if (paretoChartRef.value) {
    paretoChart = echarts.init(paretoChartRef.value, CHART_THEME);
    paretoChart.setOption(
      {
        backgroundColor: "transparent",
        grid: { top: 30, right: 30, bottom: 40, left: 50 },
        xAxis: {
          name: "",
          type: "value",
          splitLine: { lineStyle: { color: gc } },
          axisLabel: { color: tc, formatter: axisFormatter },
        },
        yAxis: {
          name: "",
          type: "value",
          splitLine: { lineStyle: { color: gc } },
          axisLabel: { color: tc, formatter: axisFormatter },
        },
        visualMap: {
          show: false,
          dimension: 2,
          min: 1,
          max: 50,
          inRange: { color: ["#313695", "#e0f3f8", "#a50026"] },
        },
        tooltip: {
          trigger: "item",
          ...getTooltipStyle(),
          formatter: (p) =>
            `<div style="font-family: var(--font-mono);">Gen: ${Math.round(p.data[2])}<br/>X: ${p.data[0].toFixed(3)}<br/>Y: ${p.data[1].toFixed(3)}</div>`,
        },
        series: [
          {
            type: "scatter",
            symbolSize: 6,
            itemStyle: { opacity: 0.7 },
            data: [],
          },
        ],
      },
      true,
    );
  }

  // 3. 箱线图
  if (boxplotChartRef.value) {
    boxplotChart = echarts.init(boxplotChartRef.value, CHART_THEME);
    boxplotChart.setOption(
      {
        backgroundColor: "transparent",
        grid: { top: 30, right: 80, bottom: 40, left: 50 },
        tooltip: {
          ...getTooltipStyle(),
          formatter: (param) => {
            if (param.componentSubType === "boxplot") {
              const v = param.data; // v 结构为 [index, min, Q1, median, Q3, max]
              return `
              <div style="font-family: var(--font-mono);">
                <b style="color: #22a87a; font-size: 14px;">${param.name} 统计分布</b><hr style="opacity: 0.1; margin: 8px 0;"/>
                <div style="display: grid; grid-template-columns: 60px 1fr; gap: 4px;">
                  <span>最大值:</span> <b>${v[5].toFixed(3)}</b>
                  <span>Q3:</span> <b>${v[4].toFixed(3)}</b>
                  <span style="color: #22a87a">中位数:</span> <b style="color: #22a87a">${v[3].toFixed(3)}</b>
                  <span>Q1:</span> <b>${v[2].toFixed(3)}</b>
                  <span>最小值:</span> <b>${v[1].toFixed(3)}</b>
                </div>
              </div>
            `;
            }
          },
        },
        xAxis: {
          type: "category",
          data: [],
          splitLine: { show: false },
          axisLabel: { color: tc },
        },
        yAxis: {
          type: "value",
          name: primaryDisplay,
          scale: true,
          boundaryGap: ["5%", "5%"],
          splitLine: { lineStyle: { color: gc } },
          axisLabel: { color: tc, formatter: axisFormatter },
        },
        series: [
          {
            name: "boxplot",
            type: "boxplot",
            itemStyle: {
              color: isDarkMode.value ? "#3b82f6" : "#2563eb",
              borderColor: "#22a87a",
              borderWidth: 1.5,
            },
            data: [],
          },
        ],
      },
      true,
    );
  }

  // 4. 正向预测仪表盘 (动态渲染多表)
  if (gaugeChartRef.value) {
    gaugeChart = echarts.init(gaugeChartRef.value, CHART_THEME);

    const gaugeSeries = outputs.map((out, index) => {
      const total = outputs.length;
      const centerX =
        total === 1 ? "50%" : `${((index + 1) * 100) / (total + 1)}%`;
      const radius = total >= 3 ? "55%" : "70%";
      const colorTheme =
        index === 0 ? "#22a87a" : index === 1 ? "#f59e0b" : "#3b82f6";

      // 读取配置的最大值，如果没有则给一个默认值
      let gaugeMax = 100;
      if (out.name === "Power") gaugeMax = currentModelMeta.value.powerMax;
      else if (out.name === "Frequency" && currentModelMeta.value.targetFreq)
        gaugeMax = currentModelMeta.value.targetFreq * 2;

      return {
        name: out.display,
        type: "gauge",
        center: [centerX, "50%"],
        radius: radius,
        min: 0,
        max: gaugeMax,
        progress: { show: true, width: 10, itemStyle: { color: colorTheme } },
        axisLine: { lineStyle: { width: 10, color: [[1, gc]] } },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: { distance: 12, color: tc, fontSize: 10 },
        pointer: { width: 4 },
        detail: {
          valueAnimation: true,
          formatter: "{value}",
          fontSize: 18,
          color: colorTheme,
          offsetCenter: [0, "40%"],
        },
        title: { offsetCenter: [0, "85%"], color: tc, fontSize: 13 },
        data: [{ value: 0, name: out.display }],
      };
    });

    gaugeChart.setOption(
      { backgroundColor: "transparent", series: gaugeSeries },
      true,
    );
  }

  // 6. 3D 曲面
  if (surfaceChartRef.value) {
    surfaceChart = echarts.init(surfaceChartRef.value, CHART_THEME);
    surfaceChart.setOption({
      title: {
        text: "点击渲染生成参数地形",
        left: "center",
        top: "center",
        textStyle: { color: tc, fontSize: 14, fontWeight: "normal" },
      },
    });
  }

  if (onlineLossChartRef.value) {
    onlineLossChart = echarts.init(onlineLossChartRef.value, CHART_THEME);
    onlineLossChart.setOption({
      backgroundColor: "transparent",
      tooltip: { trigger: 'axis', ...getTooltipStyle() },
      legend: { data: ['反向传播 Loss', '代理预测误差 (vs CST)'], textStyle: { color: tc } },
      grid: { top: 40, right: 60, bottom: 30, left: 60 },
      xAxis: { type: 'category', data: [], axisLabel: { color: tc }, splitLine: { show: false } },
      yAxis: [
        { 
          type: 'value', 
          name: '训练 Loss', 
          position: 'left', 
          splitLine: { lineStyle: { color: gc, type: 'dashed' } }, 
          axisLabel: { color: '#f59e0b' },
          nameTextStyle: { color: '#f59e0b' }
        },
        { 
          type: 'value', 
          name: '预测误差', 
          position: 'right', 
          splitLine: { show: false }, 
          axisLabel: { color: '#ef4444' },
          nameTextStyle: { color: '#ef4444' }
        }
      ],
      series: [
        { name: '反向传播 Loss', type: 'line', smooth: true, itemStyle: { color: '#f59e0b' }, lineStyle: { width: 3 }, areaStyle: { color: 'rgba(245, 158, 11, 0.1)' }, data: [] },
        { name: '代理预测误差 (vs CST)', type: 'line', smooth: true, yAxisIndex: 1, itemStyle: { color: '#ef4444' }, lineStyle: { width: 3 }, data: [] }
      ]
    }, true);
  }
};

const initOnlineLossChart = () => {
  if (!onlineLossChartRef.value || onlineLossChart) return;
  
  const tc = getThemeColor();
  const gc = getGridColor();
  
  onlineLossChart = echarts.init(onlineLossChartRef.value, CHART_THEME);
  onlineLossChart.setOption({
    backgroundColor: "transparent",
    tooltip: { trigger: 'axis', ...getTooltipStyle() },
    legend: { data: ['反向传播 Loss', '代理预测误差 (vs CST)'], textStyle: { color: tc } },
    grid: { top: 40, right: 60, bottom: 30, left: 60 },
    xAxis: { type: 'category', data: [], axisLabel: { color: tc }, splitLine: { show: false } },
    yAxis: [
      { 
        type: 'value', 
        name: '训练 Loss', 
        position: 'left', 
        splitLine: { lineStyle: { color: gc, type: 'dashed' } }, 
        axisLabel: { color: '#f59e0b' },
        nameTextStyle: { color: '#f59e0b' }
      },
      { 
        type: 'value', 
        name: '预测误差', 
        position: 'right', 
        splitLine: { show: false }, 
        axisLabel: { color: '#ef4444' },
        nameTextStyle: { color: '#ef4444' }
      }
    ],
    series: [
      { name: '反向传播 Loss', type: 'line', smooth: true, itemStyle: { color: '#f59e0b' }, lineStyle: { width: 3 }, areaStyle: { color: 'rgba(245, 158, 11, 0.1)' }, data: [] },
      { name: '代理预测误差 (vs CST)', type: 'line', smooth: true, yAxisIndex: 1, itemStyle: { color: '#ef4444' }, lineStyle: { width: 3 }, data: [] }
    ]
  }, true);
};

// 预测执行
const predictSingle = async () => {
  const model = currentModelConfig.value;
  if (!model || modelSwitching.value) return;
  message.loading("Neural Network Inference...");
  try {
    const selectedOpt =
      outputOptions.value.find((o) => o.value === localShapTarget.value) ||
      outputOptions.value[0];
    const targetIdx = selectedOpt
      ? selectedOpt.model_index !== undefined
        ? selectedOpt.model_index
        : 0
      : -1;
    const payload = {
      model_id: model.model_id,
      param_names: currentParams.value.map(p => p.cstName),
      features: currentParams.value.map((p) => p.predValue),
      target_index: targetIdx, //把索引发给后端
    };

    const res = await fetch(`${API_BASE}/nn/predict`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    const result = await res.json();

    if (isPageUnmounting || currentModelConfig.value !== model || modelSwitching.value) return;
    if (res.ok && result.raw_predictions) {
      if (currentModelConfig.value) {
        const newResults = {};

        currentModelConfig.value.outputs.forEach((out, loopIndex) => {
          // 优先读取 JSON 里的 model_index，让数据绝对对齐！
          const idx = out.model_index ?? out.index ?? loopIndex;
          let val = result.raw_predictions[idx];

          // 如果 JSON 里配置了 scale_factor (比如 0.000001 转 MW)，自动换算
          if (out.scale_factor != null) {
            val = val * out.scale_factor;
          } else if (out.name === "Efficiency" && out.display?.includes("%") && !out.unit) {
            val = val * 100;
          }

          const backendKey = out.name.toLowerCase();
          if (val !== undefined && val !== null && !isNaN(val)) {
            if (out.name === "Frequency") {
              newResults[backendKey] = val.toFixed(3);
            } else {
              newResults[backendKey] = val.toFixed(2);
            }
          } else {
            newResults[backendKey] = "--";
          }

          // 处理频率提示
          if (out.name === "Frequency") {
            const cfg = config.online.targetsList.find(t => t.name === out.name);
            const target = config.online.enable ? cfg?.target_val : config.algo.targetFreq;
            freqDeltaText.value = "";
            if (!Number.isFinite(target) || cfg?.mode !== "target") return;
            const diff = Math.abs(val - target * frequencyDisplayScale.value);
            if (diff <= cfg.tolerance * Math.abs(frequencyDisplayScale.value)) {
              freqStatusClass.value = "text-neon-green";
              freqDeltaText.value = `达标 · 偏离靶心 ${diff.toFixed(3)} ${frequencyUnit.value}`;
            } else {
              freqStatusClass.value = "text-neon-orange";
              freqDeltaText.value = `偏离靶心 ${diff.toFixed(3)} ${frequencyUnit.value}`;
            }
          }
        });

        predictionResults.value = newResults;
      }
      message.success("推演完成");
      nextTick(() => {
        if (!isPageUnmounting && currentModelConfig.value === model) renderLocalShap(result.local_shap);
      }); //触发局部特征瀑布图
    } else {
      message.error(result.detail || "后端未返回有效的预测数据");
    }
  } catch (error) {
    message.error("推演失败，检查后端连接");
  }
};

const historyTasks = ref([]);
const historyListError = ref(false);
const selectedHistoryTaskId = ref(null);
let historyRequest;

const historyTaskOptions = computed(() => {
  return historyTasks.value
    .filter(t => t.id.startsWith('nn_') && t.status !== "archived_logs")
    .map(t => ({
      label: `${t.name} (${new Date(t.created_at).toLocaleString()})`,
      value: t.id
    }));
});

const fetchHistoryTasks = async () => {
  try {
    const res = await fetch(`${API_BASE}/tasks`);
    const data = await res.json();
    if (!res.ok || !Array.isArray(data)) throw new Error("无法读取历史任务列表");
    historyTasks.value = data;
    historyListError.value = false;
  } catch (e) {
    historyListError.value = true;
  }
};

// 从数据库恢复数据并重新填充所有图表
const restoreHistoryTask = async () => {
  if (!selectedHistoryTaskId.value) return message.warning("请先选择一个历史任务");
  const taskId = selectedHistoryTaskId.value;
  const sourceConfig = historyTasks.value.find(t => t.id === taskId)?.config_json;
  const model = currentModelConfig.value;
  if (!model) return message.warning("请先加载历史任务对应的模型");
  historyRequest?.abort();
  historyRequest = new AbortController();
  const { signal } = historyRequest;
  const stillViewing = () => !signal.aborted && selectedHistoryTaskId.value === taskId &&
    currentModelConfig.value === model;
  
  clearAllData(); // 先清空当前看板
  const loading = message.loading("正在回溯历史演化数据...", { duration: 0 });

  try {
    // 1. 恢复微调日志图表 (Loss/Error)
    const logRes = await fetch(`${API_BASE}/tasks/${taskId}/nn_logs`, { signal });
    if (!logRes.ok && logRes.status !== 404) throw new Error("无法读取微调日志");
    let hasLogs = false;
    if (logRes.ok) {
      const logData = await logRes.json();
      if (!stillViewing()) return;
      
      if (logData && logData.length > 0) {
        hasLogs = true;
        // 发现存在历史微调数据，强制开启面板
        config.online.enable = true; 
        
        // 等待 Vue 将 v-if 容器渲染到 DOM 中
        await nextTick(); 
        if (!stillViewing()) return;
        
        // 补救初始化：如果图表未实例化但容器已就绪，立即初始化
        if (!onlineLossChart && onlineLossChartRef.value) {
          initOnlineLossChart();
        }

        logData.forEach(log => {
          onlineLossData.gen.push(`G${log.gen_index}`);
          onlineLossData.loss.push(log.loss);
          onlineLossData.error.push(log.error);
          onlineLossData.note = errorNote(log);
        });

        // 注入数据并渲染图表
        if (onlineLossChart) {
          onlineLossChart.setOption({
            xAxis: { data: onlineLossData.gen },
            series: [{ data: onlineLossData.loss }, { data: onlineLossData.error }]
          });
        }
      }
    }

    // 训练日志按代保存，可独立查看。样本图的轴来自当前模型，须先核对模型版本与列定义。
    const outputs = optimizableTargets.value;
    const pNames = currentParams.value.map(p => p.cstName);
    const snapshot = sourceConfig?.model_snapshot;
    const differentModel = sourceConfig?.model_id &&
      ![sourceConfig.model_id, sourceConfig.saved_model_id].includes(model.model_id);
    const inputsChanged = sourceConfig?.param_names?.length &&
      JSON.stringify(sourceConfig.param_names) !== JSON.stringify(pNames);
    const outputKeys = rows => rows.map((o, i) =>
      [o.name, o.model_index ?? o.index ?? i, o.scale_factor, o.display, o.unit, o.needs_inverse]);
    const outputsChanged = snapshot?.outputs?.length &&
      JSON.stringify(outputKeys(snapshot.outputs)) !== JSON.stringify(outputKeys(model.outputs));
    if (differentModel || inputsChanged || outputsChanged) {
      const original = sourceConfig?.model_id ? `（${sourceConfig.model_id}）` : "";
      replayNotice.value = `当前模型与历史任务${original}不匹配，未绘制样本。请加载原模型或前往数据库查看原始记录。`;
      return message.warning(replayNotice.value);
    }

    // 2. 恢复个体演化数据 (Pareto/Boxplot/Parallel)
    const indRes = await fetch(`${API_BASE}/tasks/${taskId}/individuals`, { signal });
    if (!indRes.ok) throw new Error("无法读取样本");
    const indData = await indRes.json();
    if (!stillViewing()) return;
    // 早期任务可能没有源模型 ID。逐行检查输入和测量值，保留真实的 0，跳过缺失值。
    config.plotTargets = JSON.parse(JSON.stringify(sourceConfig?.online?.targetsList || []));
    const rows = indData.individuals || [];
    const inds = rows.filter(ind => ind.is_valid !== false &&
      pNames.every(name => Number.isFinite(ind.params_json?.[name])) &&
      outputs.every(out => Number.isFinite(ind.metrics_json?.[out.name]))
    );
    if (inds.length < rows.length) {
      replayNotice.value = `有 ${rows.length - inds.length} 条历史样本无效或缺少当前模型需要的字段或读数，已跳过。请核对模型或在数据库查看原始记录。`;
      message.warning(replayNotice.value);
      if (!inds.length) return;
    }

    if (inds.length > 0) {
      // 按代分组处理数据
      const gensMap = {};
      // 提取当前模型配置的输出头，用于对齐前端平行坐标系
      const primaryTarget = outputs[0]?.name;
      const secondaryTarget = outputs.length > 1 ? outputs[1]?.name : primaryTarget;

      inds.forEach(ind => {
        // 构建帕累托数据
        const pNode = { Gen: ind.gen_index, ...ind.metrics_json };
        paretoData.push(pNode);

        //严格按模型要求的顺序组装平行坐标系数据
        const parallelRow = pNames.map(name => ind.params_json[name]);
        
        // 补上输出指标 (顺序必须是：..., secondary, primary) 适配前端 ECharts 规则
        if (primaryTarget) {
            const p1 = ind.metrics_json[primaryTarget];
            const p2 = ind.metrics_json[secondaryTarget];
            parallelRow.push(p2, p1);
        }
        parallelData.push(scaleParallelRow(parallelRow));

        // 为箱线图分组
        if (!gensMap[ind.gen_index]) gensMap[ind.gen_index] = {};
        outputs.forEach(({ name: mKey }) => {
          if (!gensMap[ind.gen_index][mKey]) gensMap[ind.gen_index][mKey] = [];
          gensMap[ind.gen_index][mKey].push(ind.metrics_json[mKey]);
        });
      });

      // 填充箱线图
      Object.keys(gensMap).sort((a, b) => a - b).forEach(gIdx => {
        const statsDict = {};
        
        Object.keys(gensMap[gIdx]).forEach(mKey => {
          const rawArr = gensMap[gIdx][mKey];
          
          // 1. 从小到大排序
          const sorted = [...rawArr].sort((a, b) => a - b);
          
          // 2. 定义百分位数计算函数 (完美对齐 NumPy percentile)
          const calcPercentile = (p) => {
            const idx = (sorted.length - 1) * p;
            const lower = Math.floor(idx);
            const upper = Math.ceil(idx);
            const weight = idx - lower;
            return sorted[lower] * (1 - weight) + sorted[upper] * weight;
          };

          // 3. 压缩为 ECharts 需要的 5 维标准统计格式
          statsDict[mKey] = [
            sorted[0],              // Min
            calcPercentile(0.25),   // Q1
            calcPercentile(0.50),   // Median
            calcPercentile(0.75),   // Q3
            sorted[sorted.length - 1] // Max
          ];
        });
        
        boxplotData.push({ gen: Number(gIdx), values: statsDict });
      });

      currentGen.value = inds.length > 0 ? Math.max(...inds.map(i => i.gen_index)) : 0;
      
      updateScatterChart();
      updateBoxplotChart();
      // 把组装好的平行坐标数据塞给图表进行重绘
      if (parallelChart) {
        parallelChart.setOption({ series: [{ data: parallelData }] });
      }
      message.success("历史数据重载完成");
    } else {
      message.info(hasLogs ? "已重载微调日志，这个任务没有保存样本。" : "这个任务没有保存微调日志或样本。");
    }
  } catch (e) {
    if (stillViewing()) message.error("恢复任务失败：" + e.message);
  } finally {
    loading.destroy();
  }
};


// 生成 3D 曲面
const generate3DScan = async () => {
  const model = currentModelConfig.value;
  if (!model || modelSwitching.value) return;
  if (scanX.value === scanY.value) return message.error("X和Y轴变量不能相同！");
  if (!scanZ.value) return message.error("请选择Z轴目标！");
  if (!surfaceChart) return;
  message.loading("正在下发矩阵计算任务...");

  try {
    const baseParams = {};
    currentParams.value.forEach((p) => (baseParams[p.cstName] = p.predValue));

    const xParam = currentParams.value.find((p) => p.cstName === scanX.value);
    const yParam = currentParams.value.find((p) => p.cstName === scanY.value);

    const selectedOutput = outputOptions.value.find(
      (o) => o.value === scanZ.value,
    );

    if (!xParam || !yParam) {
      return message.error("扫描参数配置无效，请重新选择 X/Y 轴");
    }
    if (!selectedOutput) {
      return message.error("当前输出不支持地形图，请重新选择 Z 轴指标");
    }

    const payload = {
      model_id: model.model_id,
      scan_x: scanX.value,
      scan_y: scanY.value,
      base_params: baseParams,
      x_min: xParam.min,
      x_max: xParam.max,
      y_min: yParam.min,
      y_max: yParam.max,
      grid_size: 30,

      target_index: selectedOutput.model_index,
      target_name: selectedOutput.value,
      needs_inverse: selectedOutput.needs_inverse === true,
    };

    const res = await fetch(`${API_BASE}/nn/scan3d`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await res.json();

    if (isPageUnmounting || currentModelConfig.value !== model || modelSwitching.value ||
      scanX.value !== payload.scan_x || scanY.value !== payload.scan_y || scanZ.value !== payload.target_name) return;
    if (!res.ok) {
      throw new Error(result.detail || "地形图计算失败");
    }

    if (res.ok) {
      const zScale = selectedOutput.scale_factor ?? 1;
      const axisName = selectedOutput.label || scanZ.value;

      const scaledSurfaceData = result.surface_data.map((point) => [
        point[0],
        point[1],
        point[2] * zScale,
      ]);

      const zValues = scaledSurfaceData.map((point) => point[2]);
      const minZ = Math.min(...zValues);
      const maxZ = Math.max(...zValues);

      const vMin = minZ === maxZ ? minZ - 1 : minZ - Math.abs(minZ * 0.05);
      const vMax = minZ === maxZ ? maxZ + 1 : maxZ + Math.abs(maxZ * 0.05);

      surfaceChart.setOption(
        {
          tooltip: { ...getTooltipStyle() },
          visualMap: {
            show: true,
            dimension: 2,
            min: vMin,
            max: vMax,
            inRange: {
              color: [
                "#313695",
                "#74add1",
                "#e0f3f8",
                "#fdae61",
                "#f46d43",
                "#a50026",
              ],
            },
          },
          xAxis3D: {
            type: "value",
            name: scanX.value,
            min: "dataMin",
            max: "dataMax",
          },
          yAxis3D: {
            type: "value",
            name: scanY.value,
            min: "dataMin",
            max: "dataMax",
          },

          zAxis3D: {
            type: "value",
            name: axisName,
            min: "dataMin",
            max: "dataMax",
          },

          grid3D: {
            viewControl: { projection: "perspective" },
            boxWidth: 100,
            boxDepth: 100,
            boxHeight: 80,
          },
          series: [
            {
              type: "surface",
              data: scaledSurfaceData,
              wireframe: { show: false },
            },
          ],
        },
        true,
      );

      message.success("空间矩阵渲染完毕");
    }
  } catch (error) {
    message.error(error?.message || "计算异常或超时");
  }
};

const handleResize = () => {
  [
    parallelChart,
    paretoChart,
    boxplotChart,
    surfaceChart,
    gaugeChart,
    globalImportanceChart,
    shapWaterfallChart,
    correlationHeatmapChart,
    onlineLossChart
  ].forEach((c) => c && c.resize());
};

// 通用全屏切换函数
const toggleFullscreen = (e) => {
  const card = e.currentTarget.closest(".modern-card, .chart-card");
  if (!card) return;

  if (!document.fullscreenElement) {
    // 核心修复：在进入全屏前，强制赋予当前的主题 Class，打破 #top-layer 导致的 CSS 变量失效
    card.classList.remove("light-mode", "dark-mode");
    card.classList.add(isDarkMode.value ? "dark-mode" : "light-mode");

    card.requestFullscreen().catch((err) => {
      message.error(`无法进入全屏: ${err.message}`);
    });
  } else {
    document.exitFullscreen();
  }
};

// 全屏动画需要时间，延迟 100ms 重绘图表防错位
const handleFullscreenChange = () => {
  handleResize(); // 立即触发
  setTimeout(handleResize, 100); // 动画早期
  setTimeout(handleResize, 300); // 动画晚期
  setTimeout(handleResize, 600); // 动画彻底结束后兜底
};

let unsubscribeNnCstDrop = null;
onMounted(() => {
  document.addEventListener("fullscreenchange", handleFullscreenChange);
  unsubscribeNnCstDrop = onCstFileDropped((droppedPath) => {
    if (config.online.enable && droppedPath) {
      config.online.cstPath = droppedPath;
      message.success("已填入拖入的 CST 工程路径");
    }
  });
});
onUnmounted(() => {
  isPageUnmounting = true;
  historyRequest?.abort();
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  if (wsClient) {
    wsClient.close();
    wsClient = null;
  }
  if (unsubscribeNnCstDrop) {
    unsubscribeNnCstDrop();
    unsubscribeNnCstDrop = null;
  }
  window.removeEventListener("resize", handleResize);
  document.removeEventListener("fullscreenchange", handleFullscreenChange);
  [
    parallelChart,
    paretoChart,
    boxplotChart,
    surfaceChart,
    gaugeChart,
    globalImportanceChart,
    shapWaterfallChart,
    correlationHeatmapChart,
    onlineLossChart,
  ].forEach((c) => c && c.dispose());
});

watch(isDarkMode, () => {
  const tc = getThemeColor();
  const gc = getGridColor();
  const tooltip = getTooltipStyle();

  if (parallelChart) {
    updateParallelChartAxes();
    parallelChart.setOption({ tooltip: getTooltipStyle() }); // 显式更新 tooltip
  }
  if (paretoChart) {
    paretoChart.setOption({
      xAxis: {
        axisLabel: { color: tc },
        splitLine: { lineStyle: { color: gc } },
      },
      yAxis: {
        axisLabel: { color: tc },
        splitLine: { lineStyle: { color: gc } },
      },
      tooltip,
    });
  }
  if (boxplotChart) {
    // 箱线图也需要显式更新 tooltip 样式，防止文字在白底上看不见
    boxplotChart.setOption({
      xAxis: { axisLabel: { color: tc } },
      yAxis: {
        axisLabel: { color: tc },
        splitLine: { lineStyle: { color: gc } },
      },
      tooltip: getTooltipStyle(),
    });
  }
  if (gaugeChart) {
    const opts = gaugeChart.getOption();
    if (opts.series) {
      opts.series.forEach((s) => {
        if (s.title) s.title.color = tc;
        if (s.axisLabel) s.axisLabel.color = tc;
      });
      gaugeChart.setOption(opts);
    }
  }
  if (surfaceChart)
    surfaceChart.setOption({ title: { textStyle: { color: tc } }, tooltip });

  if (globalImportanceChart) {
    globalImportanceChart.setOption({
      xAxis: {
        axisLabel: { color: tc },
        splitLine: { lineStyle: { color: gc } },
      },
      yAxis: { axisLabel: { color: tc } },
      series: [{ label: { color: tc } }],
      tooltip,
    });
  }
  if (shapWaterfallChart) {
    shapWaterfallChart.setOption({
      xAxis: {
        axisLabel: { color: tc },
        splitLine: { lineStyle: { color: gc } },
      },
      yAxis: { axisLabel: { color: tc } },
      tooltip,
    });
  }
  if (correlationHeatmapChart) {
    correlationHeatmapChart.setOption({
      xAxis: { axisLabel: { color: tc } },
      yAxis: { axisLabel: { color: tc } },
      series: [{ itemStyle: { borderColor: gc } }],
      tooltip,
    });
  }
  if (onlineLossChart) {
    onlineLossChart.setOption({
      legend: { textStyle: { color: tc } },
      xAxis: { axisLabel: { color: tc } },
      yAxis: [
        { splitLine: { lineStyle: { color: gc } } },
        { splitLine: { show: false } },
      ],
      tooltip,
    });
  }
});
</script>

<style scoped>
/* ==========================================================================
   NeuralNet — Unified Borderless Elevated Card Workbench (Tokens-Driven)
   ========================================================================== */
.cst-container {
  display: flex;
  gap: var(--gap-card);
  height: calc(100vh - var(--app-header-height));
  /* 工作台页内容密集，打开 AI 面板后还要让出 360px，左右留白比首页窄 */
  padding: var(--pad-page-y) 24px;
  box-sizing: border-box;
  overflow: hidden;
  background-color: var(--bg-page);
  color: var(--text-primary);
}

.sidebar {
  flex: 0 0 388px;
  min-width: 340px;
  height: 100%;
  padding: var(--pad-card);
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: none;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
}

.sidebar a {
  text-decoration: none;
}

.sidebar-header {
  margin-bottom: 14px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--table-divider);
}

.sidebar-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}

.sidebar-title-row h2 {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  margin: 0;
  font-size: var(--fs-page);
  font-weight: 600;
  line-height: 1.25;
  color: var(--text-primary);
}

.sidebar > :deep(.n-scrollbar) {
  flex: 1;
  min-height: 0;
  max-height: none !important;
  padding-right: 6px !important;
}

.main-content {
  flex: 1;
  min-width: 0;
  height: 100%;
  padding: 0 4px 0 0;
  display: flex;
  flex-direction: column;
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-gutter: stable;
  background: transparent;
}

.modern-card,
.chart-card {
  min-width: 0 !important;
  min-height: 0 !important;
  overflow: hidden;
  border: none !important;
  border-radius: var(--radius-card) !important;
  background-color: var(--surface-card) !important;
  box-shadow: var(--shadow-card) !important;
  color: var(--text-primary);
}

/* Nested cards in the sidebar are trays: one step darker than the sidebar, inset shadow */
.sidebar .modern-card {
  margin-bottom: 14px;
  background-color: var(--tray-bg) !important;
  background-image: none !important;
  box-shadow: var(--tray-shadow) !important;
}

.card-title {
  font-size: var(--fs-title);
  font-weight: 600;
  color: var(--text-primary);
}

.card-title-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.help-tip-icon {
  cursor: help;
  margin-left: 4px;
  vertical-align: -2px;
  color: var(--text-muted);
}

.cst-container :deep(.n-card-header) {
  padding: 14px 16px 10px;
  border-bottom: 1px solid var(--table-divider);
  background: transparent !important;
}

.cst-container :deep(.n-card__content) {
  min-width: 0 !important;
  min-height: 0 !important;
  padding: 14px 16px;
}

.chart-card :deep(.n-card__content) {
  padding: 0;
}

.inner-panel,
/* Panels inside a nested card hold things the user operates (sliders, inputs), so they
   stand up like a control instead of sitting in a second recess. .inner-panel and
   .param-bound-box are trays by the site-wide rule; inside a nested card (itself a
   tray) they stand up the same way. */
.strategy-phase-panel,
.topology-flow-panel,
.frequency-target-panel {
  border: 0;
  border-radius: var(--radius-control);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring);
}

.sidebar .modern-card .inner-panel,
.sidebar .modern-card .param-bound-box {
  background-color: var(--ctl-bg) !important;
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring) !important;
}

.inner-panel,
.strategy-phase-panel,
.frequency-target-panel {
  padding: 12px 14px;
}

.inner-panel {
  margin-top: 8px;
}

.strategy-phase-panel {
  margin-top: 4px;
}

.frequency-target-panel {
  margin-bottom: 16px;
}

.param-bound-box {
  padding: 10px 12px;
  background-color: var(--surface-subtle);
}

.param-name {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 6px;
  color: var(--text-secondary);
}

.card-header {
  padding: 12px 16px;
  border-bottom: 1px solid var(--table-divider);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  background: transparent;
}

.echarts-container {
  position: relative !important;
  width: 100%;
  height: 100%;
  flex: 1;
  min-height: 0 !important;
  min-width: 0 !important;
  border-radius: 0 0 var(--radius-card) var(--radius-card);
  overflow: hidden;
}

.action-area {
  margin-top: 12px;
  padding-top: 14px;
  border-top: 1px solid var(--table-divider);
  background: transparent;
}

.start-btn {
  width: 100%;
  height: 44px;
  border-radius: var(--radius-control);
  font-size: 14px;
  font-weight: 600;
}

:deep(.n-form-item) {
  margin-bottom: 12px;
}

:deep(.n-form-item .n-form-item-label) {
  font-weight: 500;
  font-size: 13px;
  margin-bottom: 6px;
}

.empty-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
  color: var(--text-secondary);
  font-size: 15px;
  gap: 10px;
}

.main-content > :deep(.n-tabs) {
  flex: 0 0 auto !important;
  min-height: 0;
  overflow: visible;
}

.main-content > :deep(.n-tabs .n-tabs-pane-wrapper) {
  flex: 0 0 auto !important;
  min-height: 0;
  overflow: visible !important;
}

.text-sub {
  color: var(--text-secondary);
}

.text-neon-white,
.text-neon-green,
.text-neon-orange,
.text-neon-blue {
  font-size: 28px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
}

.text-neon-white {
  color: var(--text-primary);
}

.text-neon-green {
  color: var(--accent-success);
}

.text-neon-orange {
  color: var(--accent-amber);
}

.text-neon-blue {
  color: var(--accent-primary);
}

.addon-banner {
  margin-bottom: 14px;
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background-color: var(--accent-amber-soft);
  box-shadow: var(--tray-shadow);
  color: var(--text-primary);
  font-size: 13px;
  line-height: 1.55;
}

.addon-banner-title {
  font-weight: 600;
  color: var(--accent-amber);
  margin-bottom: 4px;
}

.addon-banner-desc {
  color: var(--text-secondary);
  margin-bottom: 10px;
}

.clear-data-btn {
  height: 44px !important;
  flex-shrink: 0;
}

/* 与联合优化抽屉页签对齐的凹槽轨道 + 凸起深色胶囊 */
.nn-workspace-tabs :deep(.n-tabs-rail) {
  display: flex;
  padding: 4px !important;
  border-radius: 12px !important;
  background-color: var(--tray-bg) !important;
  box-shadow: var(--tray-shadow);
}

.nn-workspace-tabs :deep(.n-tabs-tab) {
  flex: 1 1 0;
  justify-content: center;
  height: 36px;
  font-weight: 500;
}

.nn-workspace-tabs :deep(.n-tabs-tab.n-tabs-tab--active) {
  box-shadow: var(--ctl-lift) !important;
  font-weight: 600;
}

.online-log-box {
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  border-radius: var(--radius-chip);
  padding: 8px 10px;
  height: 92px;
  overflow-y: hidden;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
}

.chart-surface-fill {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  background: var(--tray-bg);
  border-radius: 0 0 var(--radius-card) var(--radius-card);
  overflow: hidden;
}

.surface-stage {
  flex: 1;
  background: var(--tray-bg);
}

.chart-placeholder-text {
  color: var(--text-muted);
  font-size: 13px;
  display: inline-block;
  padding: 12px;
}

.prediction-tile {
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  border: 0;
  border-radius: var(--radius-control);
  padding: 16px;
  text-align: center;
  display: flex;
  flex-direction: column;
  justify-content: center;
  height: 100%;
}

.prediction-tile-label {
  font-size: 14px;
  color: var(--text-secondary);
  margin-bottom: 8px;
}

.fixed-extract-rule {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  align-items: center;
  min-height: 34px;
  padding: 0 12px;
  background-color: var(--ctl-bg);
  color: var(--text-primary);
  font-size: var(--fs-body);
  font-weight: 500;
  border-radius: 0 var(--radius-control) var(--radius-control) 0;
}

.hard-constraint-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
  align-items: end;
}

.hard-constraint-cell {
  min-width: 0;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
}

/* Validation modal subpanels — aligned with CstOpt semantic tinted trays */
.validation-intro-panel,
.validation-target-card,
.validation-soft-panel,
.validation-hard-panel {
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.validation-intro-panel {
  margin-bottom: 16px;
  padding: 14px 16px;
}

.validation-target-card {
  margin-bottom: 16px;
  padding: 18px;
}

.validation-soft-panel,
.validation-hard-panel {
  padding: 14px;
  border-radius: var(--radius-chip);
}

.validation-soft-panel {
  margin-bottom: 14px;
  background-color: var(--accent-success-soft);
}

.validation-hard-panel {
  background-color: var(--accent-amber-soft);
}

.dark-mode .validation-soft-panel {
  background-color: rgba(45, 212, 191, 0.16);
}

.dark-mode .validation-hard-panel {
  background-color: rgba(251, 113, 133, 0.24);
}

/* Fullscreen support */
.modern-card:fullscreen,
.chart-card:fullscreen {
  width: 100vw;
  height: 100vh !important;
  margin: 0 !important;
  border-radius: 0 !important;
  display: flex;
  flex-direction: column;
  z-index: 9999;
  padding: 16px;
  overflow: hidden;
  background-color: var(--surface-card) !important;
  color: var(--text-primary);
}

.modern-card:fullscreen .echarts-container,
.chart-card:fullscreen .echarts-container {
  flex: 1 !important;
  height: 100% !important;
  min-height: 0;
}

@media (max-width: 1100px) {
  .cst-container {
    flex-direction: column;
    height: auto;
    overflow: visible;
    padding: 16px;
  }

  .sidebar {
    flex: none;
    width: 100%;
    min-width: 0;
    height: auto;
  }
}
</style>
