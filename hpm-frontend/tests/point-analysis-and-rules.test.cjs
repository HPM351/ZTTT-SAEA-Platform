const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

test("old explicit objective mismatch keeps raw values without declaring an efficiency winner", async () => {
  const scores = await import("../src/utils/boScore.js");
  const { analyzePoint } = await import("../src/utils/boPointAnalysis.js");
  const config = { algo: { type: "BO-ONLINE", bo: { objective: "gone" } },
    targetsList: [{ name: "效率", mode: "maximize" }] };
  assert.equal(scores.coldBoObjective(config), null);
  assert.match(scores.scoreColumnTitle(config), /主目标失配/);
  const row = { id: 1, score: -3, is_valid: true, metrics_json: { 效率: 30 } };
  const info = analyzePoint(row, { id: "sim_1", config_json: config }, [row]);
  assert.equal(info.isTopChampion, false);
  assert.equal(info.rankText, "--");
});

test("invalid batch scores, confirmations and sweep placeholders cannot become champions", async () => {
  const { analyzePoint, bestRankedPoint } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const bad = { id: 1, is_valid: false, score: -50000 };
  const check = { id: 2, is_valid: true, score: 100, metrics_json: { _bo: { phase: "confirmation" } } };
  const old = { id: 3, score: -60000 };
  const rows = [bad, check, old];
  const task = { id: "sim_test", config_json: { algo: { type: "BO" } } };
  assert.equal(bestRankedPoint([bad]), null);
  assert.equal(bestRankedPoint(rows), old);
  assert.equal(analyzePoint(bad, task, rows).isTopChampion, false);
  const ranked = analyzePoint(old, task, rows);
  assert.equal(ranked.rankText, "第 1 / 1 名");
  assert.equal(ranked.isNewBest, true);
  const sweep = { id: 4, score: 0, is_valid: true };
  assert.equal(analyzePoint(sweep, { id: "sweep_test" }, [sweep]).isTopChampion, false);
});

test("point analysis distinguishes joint tuning, constraint progress and recovery from measured failure", async () => {
  const { analyzePoint } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const report = bo => analyzePoint({ is_valid: false, metrics_json: { _bo: { phase: "search", ...bo } } },
    { id: "sim_test", config_json: { algo: { type: "BO-COLD" } } });
  const moved = report({
    status: "infeasible",
    band: { kind: "pullIn", from: 3, variable: "x", position: 1.234567,
      positions: { x: 1.234567, y: 0, z: -4.2 }, predicted_frequency: 5.8 },
    band_skipped: [5, 8],
    progress: { kind: "single_constraint", distance: 0.2, blocked: ["功率_fluc_rel"], failures: 0 },
    retry_log: [{ stage: "postprocessing" }, { stage: "result_read", target: "效率" }],
  });
  const detail = moved.strategyImpacts.find(s => s.key === "band").detail;
  assert.ok(detail.includes("从第 3 点出发，把 x 改到 1.234567、y 改到 0、z 改到 -4.2"));
  assert.equal(detail.split("x 改到").length, 2);
  assert.ok(detail.includes("预测频率为 5.8"));
  assert.ok(detail.includes("第 5、8 点"));
  assert.deepEqual(Object.fromEntries(moved.stepRows), {
    本步进展: "仅一项超限的设计取得进展", 归一化总超限量: "0.2", 未通过项: "功率 波动（相对）",
    停滞计数: 0, 自动恢复记录: "继续等待后处理 → 重读本次结果（效率）",
  });
  assert.equal(moved.errorText, null);
  const failed = report({ status: "solve_error", error: "CST error", failure_kind: "license",
    progress: { kind: "unmeasured", failures: 2 } });
  assert.equal(failed.errorText, "CST error");
  assert.deepEqual(Object.fromEntries(failed.stepRows), {
    本步进展: "测量不完整，不计入停滞", 停滞计数: 2, 失败原因: "许可证异常",
  });
  assert.deepEqual(report({ status: "feasible" }).stepRows, []);
  const linked = report({ status: "infeasible", progress: { kind: "nearer", distance: 0.05,
    blocked: ["频率", "频率_side_ratio"], linked_side_ratios: ["频率_side_ratio"] } });
  assert.match(Object.fromEntries(linked.stepRows).超限量说明, /含主峰本身.*合并计分.*逐项检查/);
  const closer = report({ status: "infeasible", selection_audit: { near_centers: [4, 11, 6] },
    progress: { kind: "nearer", failures: 0, distance: 0.00601234 } });
  assert.deepEqual(Object.fromEntries(closer.stepRows), {
    候选池的近可行起点: "第 4 点、第 11 点、第 6 点", 本步进展: "总超限量降低",
    归一化总超限量: "0.00601234", 停滞计数: 0,
  });
});

test("objective and displayed score skip blank result paths, preserving pathless legacy tasks", async () => {
  const { coldBoObjective, trueScore } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boScore.js")).href
  );
  const config = { algo: { type: "BO-COLD" }, targetsList: [
    { name: "效率", mode: "maximize", path: " " }, { name: "cost", mode: "minimize", path: "value" },
  ] };
  assert.equal(coldBoObjective(config).name, "cost");
  assert.equal(trueScore(-3, config), 3);
  config.targetsList.forEach(t => delete t.path);
  assert.equal(coldBoObjective(config).name, "效率");
});

test("point drawer reads the per-point signal diagnosis and leaves old records blank", async () => {
  const { analyzePoint, signalRows, signalSummary } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const diagnosis = {
    kind: "anomalous_peak", label: "异常主峰",
    reasons: ["次峰幅度达到主峰的 95%，只凭幅度分不出主峰"], advice: [], samples: 1600,
    unit: { time: "CST 原单位", value: "GHz" },
    peaks: { main: 5.75, in_band: true, ambiguous: true },
    window: { enabled: true, start: 8, covers: true }, drift: { verdict: "drifting" },
  };
  const row = { id: 9, is_valid: true, score: 1, metrics_json: {
    频率: 5.75, 频率_side_ratio: 0.02, 频率_signal: diagnosis, 功率: 1.2 } };
  const analysis = analyzePoint(row, { id: "sim_test", config_json: { algo: { type: "BO-COLD" } } });
  assert.deepEqual(analysis.signals, [{
    name: "频率", kind: "anomalous_peak", label: "异常主峰",
    head: "异常主峰 · 主峰 5.75（频谱原单位）",
    note: "次峰幅度达到主峰的 95%，只凭幅度分不出主峰",
    detail: "异常主峰 · 主峰 5.75（频谱原单位）；统计窗落在稳态区间内；后段漂移；"
      + "依据：次峰幅度达到主峰的 95%，只凭幅度分不出主峰",
  }]);
  // 诊断是附加读数，不冒充测量值
  assert.deepEqual(analysis.measuredMetrics.map(item => item.name), ["频率", "功率"]);
  // 旧记录与频谱路径没有这一项时不补默认值
  assert.deepEqual(signalRows({ 频率: 5.75 }), []);
  assert.equal(signalSummary(null), null);
  const weak = signalRows({ 功率_signal: { kind: "weak", reasons: [], advice: ["换更大激励再判"] } });
  assert.deepEqual(weak, [{ name: "功率", kind: "weak", label: "弱信号", head: "弱信号", note: "换更大激励再判",
    detail: "弱信号；建议：换更大激励再判" }]);
  assert.equal(signalSummary({ kind: "steady_something" }).label, "steady_something");
});

test("DataCenter drawer renders the signal verdict next to the step rows", () => {
  const src = fs.readFileSync(path.join(__dirname, "../src/views/DataCenter.vue"), "utf8");
  assert.ok(src.includes("currentPointAnalysis.signals"), "signal rows rendered in the drawer");
  assert.ok(src.includes("信号诊断 ·"), "signal rows are labelled");
});

test("point analysis shows which points each model took and what it predicted at this one", async () => {
  const { analyzePoint, modelRows, pointModels, MODEL_CAUSE_LABELS } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const models = [{
    key: "objective:功率", kind: "objective", role: "主目标", metric: "功率", target: "功率",
    direction: "maximize", unit: "GW", unit_declared: true, quantity: "power", extract: "time_mean",
    reliability: "mean", used_by: ["主目标"], count: 2, total: 3, training: [1, 3],
    excluded: [{ index: 2, cause: "unreliable", reason: "主峰幅度只有频谱中位幅度的 3.1 倍，均值不可靠" }],
    duplicates: [], notes: [], scale: null, slope_ready: false, slope_reason: null,
    predicted: 1.4, sd: 0.2, probability: null, noise_source: "likelihood", alpha: 1.49e-08, reason: null,
  }, {
    key: "constraint:频率", kind: "constraint", role: "约束", metric: "频率", direction: "interval",
    unit: "GHz", unit_declared: true, quantity: "frequency", extract: "freq_peak", reliability: "peak",
    used_by: ["频率定频约束"], count: 0, total: 3, training: [],
    excluded: [{ index: 1, cause: "status", reason: "求解失败" },
      { index: 3, cause: "missing", reason: "频率 没有读数" }],
    duplicates: [{ index: 2, reason: "与第 1 点同一设计" }], notes: [], scale: null,
    slope_ready: false, slope_reason: null, predicted: null, sd: null, probability: null,
    noise_source: null, alpha: null, reason: "没有可拟合的样本",
  }];
  const row = {
    id: 9, is_valid: true, score: 1,
    metrics_json: { 功率: 1.4, 频率: 5.8, _bo: { phase: "search", selection_audit: { models } } },
  };
  const analysis = analyzePoint(row, { id: "sim_test", config_json: { algo: { type: "BO-COLD" } } });
  assert.equal(analysis.models.length, 2);
  assert.equal(analysis.models[0].label, "主目标·功率（GW）");
  assert.equal(analysis.models[0].head, "训练样本 2 / 3 点 · 排除 信号不可信 1");
  assert.equal(analysis.models[0].directionLabel, "越大越好");
  assert.ok(analysis.models[0].detail.includes("入模第 1、3 点"));
  assert.ok(analysis.models[0].detail.includes("第 2 点未入模：信号不可信（主峰幅度只有频谱中位幅度的 3.1 倍，均值不可靠）"));
  assert.ok(analysis.models[0].detail.includes("这个点上模型预测 1.4 GW ± 0.2"));
  assert.equal(analysis.models[0].prediction.text, "1.4 GW ± 0.2");
  assert.equal(analysis.models[0].unavailable, null);
  // 同一个点在别的模型里可能一个样本都没有：预测是预测，实测是实测
  assert.deepEqual(analysis.models[1].kept, []);
  assert.equal(analysis.models[1].label, "约束·频率（GHz）");
  assert.equal(analysis.models[1].directionLabel, "落进区间");
  assert.equal(analysis.models[1].prediction, null);
  assert.ok(analysis.models[1].detail.includes("这一点都没入模"));
  assert.ok(analysis.models[1].detail.includes("第 1 点未入模：求解未完成（求解失败）"));
  assert.ok(analysis.models[1].detail.includes("第 3 点未入模：读数缺失（频率 没有读数）"));
  assert.ok(analysis.models[1].detail.includes("第 2 点是同一设计的复测（与第 1 点同一设计）"));
  assert.ok(analysis.models[1].detail.includes("这个点上没有预测：没有可拟合的样本"));
  assert.equal(analysis.models[1].head, "训练样本 0 / 3 点 · 排除 求解未完成 1、读数缺失 1");
  assert.equal(MODEL_CAUSE_LABELS.duplicate, "同一设计的复测");
  // 名额点的准入记在 GP 裁判记录里；旧记录两项都没有，读回是空
  assert.deepEqual(modelRows(undefined), []);
  assert.deepEqual(pointModels({}), []);
  assert.deepEqual(pointModels({ phase: "search" }), []);
  assert.equal(pointModels({ selection_audit: { gp_judge: { models } } }).length, 2);
  assert.equal(analysis.measuredMetrics.map(item => item.name).join(","), "功率,频率");
});

test("DataCenter drawer and the CstOpt point detail both render the per-model admission", () => {
  const drawer = fs.readFileSync(path.join(__dirname, "../src/views/DataCenter.vue"), "utf8");
  assert.ok(drawer.includes("currentPointAnalysis.models"), "per-model rows rendered in the drawer");
  assert.ok(drawer.includes("逐模型准入 ·"), "per-model rows are labelled");
  const detail = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  assert.ok(detail.includes("pointModels(bo)"), "point detail reads the per-model admission");
  assert.ok(detail.includes("逐模型准入与预测（这一步的模型）"), "point detail section is labelled");
});

test("the drawer and the point detail explain a reused design from another task", async () => {
  const { analyzePoint, boStepRows, REUSE_CAUSE_LABELS, BO_PHASE_LABELS } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  assert.equal(BO_PHASE_LABELS.reuse, "历史复验");
  assert.equal(REUSE_CAUSE_LABELS.duplicate, "同一设计已复用");
  const row = {
    id: 3, is_valid: true, score: 1.05,
    metrics_json: { 功率: 1.05, 频率: 5.76, _bo: {
      phase: "reuse", label: "历史复验", status: "feasible", seconds: 12.5,
      reuse: { source: "sim_old", source_index: 6,
        previous: { status: "feasible", label: "测试点", score: 1.0, constraints: { 频率: 5.76 } } } } },
  };
  const analysis = analyzePoint(row, { id: "sim_new", config_json: { algo: { type: "BO-COLD" } } });
  assert.equal(analysis.roleBadge, "历史复验点");
  const rows = Object.fromEntries(analysis.stepRows);
  assert.equal(rows["历史复用"], "取自同一工程的历史任务 sim_old 第 6 点，按当前口径重判后复验");
  assert.equal(rows["上次的判定"], "达标");
  assert.equal(rows["上次的来历"], "测试点");
  assert.equal(rows["上次的得分"], 1);
  assert.ok(rows["上次记下的约束读数"].includes("频率 5.76"));
  // 旧记录没有这一项：不补默认值
  assert.deepEqual(boStepRows({ phase: "search" }), []);
  assert.deepEqual(boStepRows({ phase: "reuse", reuse: null }), []);
});

test("model admission keeps the H numbers of reused observations", async () => {
  const { modelRows } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const rows = modelRows([{
    key: "objective:功率", kind: "objective", role: "主目标", metric: "功率", direction: "maximize",
    unit: "GW", count: 1, total: 2, training: ["H6", 3],
    excluded: [{ index: "H2", cause: "not_usable", reason: "主目标判据未过" }],
    duplicates: [{ index: 3, reason: "与第 H6 点是同一设计" }],
    predicted: null, reason: "样本不足",
  }]);
  assert.deepEqual(rows[0].kept, ["H6", "3"]);
  assert.equal(rows[0].excluded[0].index, "H2");
  assert.ok(rows[0].detail.includes("入模第 H6、3 点"));
  assert.ok(rows[0].detail.includes("第 H2 点未入模：不满足本模型判据（主目标判据未过）"));
  assert.ok(rows[0].detail.includes("第 3 点是同一设计的复测（与第 H6 点是同一设计）"));
});

test("CstOpt exposes the reuse switch and counts it in the simulation budget", () => {
  const src = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  assert.ok(src.includes("config.algo.bo.reuse.enabled"), "reuse switch in the advanced settings");
  assert.ok(src.includes("config.algo.bo.reuse.verify"), "re-verification count in the advanced settings");
  assert.ok(src.includes("coldBoReuseBudget"), "the budget counts re-verification points");
  const summary = fs.readFileSync(path.join(__dirname, "../src/components/BoPlanSummary.vue"), "utf8");
  assert.ok(src.includes('<BoPlanSummary :plan="plan"'), "each editor mode uses the same budget summary");
  assert.ok(summary.includes("历史复验 {{ plan.budget.verify_requested }}"), "the budget breakdown names reserved verifications");
  const drawer = fs.readFileSync(path.join(__dirname, "../src/views/DataCenter.vue"), "utf8");
  assert.ok(drawer.includes("currentPointAnalysis.stepRows"), "step rows rendered in the drawer");
});

test("CstOpt puts algorithm before targets in both sidebar and workspace tabs", () => {
  const src = fs.readFileSync(
    path.join(__dirname, "../src/views/CstOpt.vue"),
    "utf8",
  );
  const sideAlgo = src.indexOf("openConfigWorkspace('algorithm')");
  const sideTargets = src.indexOf("openConfigWorkspace('targets')");
  assert.ok(sideAlgo > 0 && sideTargets > 0, "both sidebar launch cards exist");
  assert.ok(sideAlgo < sideTargets, "sidebar algorithm card precedes targets card");

  const tabAlgo = src.indexOf('name="algorithm"');
  const tabTargets = src.indexOf('name="targets"');
  assert.ok(tabAlgo > 0 && tabTargets > 0, "both drawer tab panes exist");
  assert.ok(tabAlgo < tabTargets, "drawer algorithm tab precedes targets tab");
});

test("CstOpt limits extract methods by optimization mode and uses CSS grid for rigid constraints", () => {
  const src = fs.readFileSync(
    path.join(__dirname, "../src/views/CstOpt.vue"),
    "utf8",
  );
  assert.ok(src.includes("EXTRACT_OPTIONS_MAX_MIN"), "max/min extract options defined");
  assert.ok(src.includes("handleTargetModeChange"), "mode change handler wired");
  assert.ok(src.includes("fixed-extract-rule"), "target mode shows fixed default peak rule");
  assert.ok(src.includes("hard-constraint-grid"), "rigid constraints use aligned CSS grid");
});

test("DataCenter uses centered 4-column pill rail and point strategy analysis", () => {
  const src = fs.readFileSync(
    path.join(__dirname, "../src/views/DataCenter.vue"),
    "utf8",
  );
  assert.ok(src.includes("task-filter-rail"), "recessed 4-col task filter rail present");
  assert.ok(src.includes("strategy-impact-tray"), "strategy impact matrix rendered in drawer");
  assert.ok(src.includes("analyzePoint("), "uses boPointAnalysis analyzer");
});

test("boPointAnalysis accurately explains point roles and enabled strategy impacts", async () => {
  const mod = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const { analyzePoint } = mod;

  const boTask = {
    id: "sim_test_bo",
    name: "测试BO",
    config_json: {
      algo: {
        type: "BO-COLD",
        bo: {
          llmAssist: { enabled: true },
          band: { enabled: true },
          lock: { enabled: true, softOn: false },
          trust: { challengers: true },
          anchor: { radius: 0.2 },
          physics: {
            quota: { enabled: true, count: 4, every: 3 },
            workingRatio: { enabled: true, low: 1.05, high: 1.35, throughout: true },
          },
        },
      },
    },
  };

  // 1. 锁频投影点
  const lockRow = {
    id: 101,
    gen_index: 31,
    ind_index: 1,
    score: 1.11,
    params_json: { Va: 524326 },
    metrics_json: {
      "功率 (GW)": 1.11,
      "频率 (GHz)": 5.84,
      _bo: {
        phase: "search",
        label: "锁频投影",
        status: "feasible",
        seconds: 290.3,
        strategy: "cEI",
        model: "GP",
        feasibility: 0.67,
        prediction: 1.11,
        selection_audit: {
          coverage_count: 45,
          sensitivity_count: 84,
          selected_source: "锁频投影",
          changed_choice: true,
          max_normalized_parameter_difference: 0.65,
          selected_choice: { predicted_frequency: 5.84, predicted_objective: 1.11, anchored: true },
          coverage_choice: { predicted_frequency: 5.77, predicted_objective: 1.26 },
          anchored_candidates: 12,
        },
        constraints: { "频率 (GHz)": 5.84, "效率 (%)_fluc_rel": 0.015 },
      },
    },
  };

  const lockReport = analyzePoint(lockRow, boTask, [lockRow]);
  assert.equal(lockReport.roleBadge, "锁频投影选点");
  assert.equal(lockReport.statusLabel, "达标");
  const lockImpact = lockReport.strategyImpacts.find((s) => s.key === "lock");
  assert.equal(lockImpact?.level, "modified");
  assert.ok(lockImpact?.detail.includes("5.84"));
  const anchorImpact = lockReport.strategyImpacts.find((s) => s.key === "anchor");
  assert.equal(anchorImpact?.tag, "命中锚点");

  // 2. LLM 名额点
  const quotaRow = {
    id: 102,
    gen_index: 35,
    ind_index: 1,
    score: 1.97,
    params_json: { Va: 540000 },
    metrics_json: {
      "功率 (GW)": 1.97,
      _bo: {
        phase: "search",
        label: "名额·LLM·改进",
        status: "feasible",
        strategy: "名额",
        quota: {
          ordinal: 5,
          proposer: "llm",
          role: "improve",
          item: { role: "improve", reason: "抬升电压提高功率", working_ratio: 1.18 },
        },
        selection_audit: {
          gp_judge: {
            rank: 4,
            pool: 120,
            feasible_prob: 0.43,
            predicted_objective: 1.93,
            selected_label: "覆盖",
          },
        },
      },
    },
  };
  const quotaReport = analyzePoint(quotaRow, boTask, [lockRow, quotaRow]);
  assert.equal(quotaReport.roleBadge, "大模型名额 #5 · 改进");
  assert.equal(quotaReport.isTopChampion, true);
  const llmImpact = quotaReport.strategyImpacts.find((s) => s.key === "llm");
  assert.equal(llmImpact?.level, "primary");
  assert.ok(llmImpact?.detail.includes("抬升电压提高功率"));
  assert.ok(quotaReport.gpJudgeRows.some((r) => r.value.includes("4 / 120")));

  // 3. 尽快进带点
  const bandRow = {
    id: 103,
    gen_index: 21,
    ind_index: 1,
    score: 1.42,
    params_json: { anode_cavity_r: 28.125 },
    metrics_json: {
      _bo: {
        phase: "search",
        label: "拉进带",
        status: "feasible",
        strategy: "进带",
        band: { kind: "pullIn", from: 20, variable: "anode_cavity_r", position: 28.125 },
      },
    },
  };
  const bandReport = analyzePoint(bandRow, boTask, [bandRow]);
  assert.equal(bandReport.roleBadge, "进带 · 拉入点");
  const bandImpact = bandReport.strategyImpacts.find((s) => s.key === "band");
  assert.equal(bandImpact?.level, "primary");
  assert.ok(bandImpact?.detail.includes("anode_cavity_r"));

  // 4. 卡住后大模型换片区的落点：不一定排在周期名额的那一步上，没有序号，按角色认
  const jumpRow = {
    id: 104,
    gen_index: 24,
    ind_index: 1,
    score: 0.502,
    params_json: { Va: 250000 },
    metrics_json: {
      "效率 (%)": 50.2,
      _bo: {
        phase: "search",
        label: "换片区·LLM",
        status: "feasible",
        strategy: "换片区",
        radius: 0.35,
        quota: {
          ordinal: null,
          proposer: "llm",
          role: "jump",
          target_role: "jump",
          trigger: "stuck",
          stuck: 4,
          attempt: 1,
          item: { role: "explore", reason: "换到阴极更小的一片" },
        },
      },
    },
  };
  const jumpReport = analyzePoint(jumpRow, boTask, [jumpRow]);
  assert.equal(jumpReport.roleBadge, "换片区落点 · 第 1 次");
  const jumpImpact = jumpReport.strategyImpacts.find((s) => s.key === "llm");
  assert.equal(jumpImpact?.name, "LLM 助手 · 换片区");
  assert.ok(jumpImpact?.detail.includes("连续 4 个常规步未取得进展"));
  const jumpLock = jumpReport.strategyImpacts.find((s) => s.key === "lock");
  assert.ok(jumpLock?.detail.includes("换片区的落点"));
  assert.equal(jumpReport.strategyImpacts.find((s) => s.key === "gp_trust")?.tag, "辅助评估");

  // 5. 会话里的步：中心是现成的被挡点，或者大模型换片区的落点
  const sessionRow = (source) => ({
    id: 105,
    gen_index: 26,
    ind_index: 1,
    params_json: { Va: 246000 },
    metrics_json: {
      _bo: {
        phase: "search",
        label: "覆盖",
        status: "infeasible",
        strategy: "cEI",
        model: "GP",
        radius: 0.0875,
        challenger: { index: 25, objective: 50.2, source },
      },
    },
  });
  const fromLanding = analyzePoint(sessionRow("llm"), boTask, []);
  assert.equal(fromLanding.roleBadge, "挑战者会话里的点");
  assert.ok(fromLanding.roleNote.includes("半径 0.0875") && fromLanding.roleNote.includes("换片区的落点"));
  for (const [mode, wording] of [["minimize","读数更低"], ["maximize","读数更高"], [null,"表现更好"]]) {
    const cfg = { algo: {type:"BO-COLD",bo:{objective:"P"}}, targetsList:mode ? [{name:"P",mode}] : [] };
    const item = analyzePoint(sessionRow("blocked"), {id:"sim_direction",config_json:cfg}, []);
    assert.ok(item.roleNote.includes(wording));
    assert.ok(item.strategyImpacts.find(s=>s.key==="challenger").detail.includes(wording));
  }
  const aroundBlocked = analyzePoint(sessionRow("blocked"), boTask, []);
  assert.ok(aroundBlocked.roleNote.includes("半径 0.0875") && aroundBlocked.roleNote.includes("差一点可行"));
  assert.equal(aroundBlocked.strategyImpacts.find((s) => s.key === "challenger")?.tag, "主导本点");
});

test("points of the old runs keep their note about the injected candidates; points of current runs never get it", async () => {
  // 候选注入在 12-08 的清洗里从引擎删掉了。清洗之前跑的旧任务，点记录里还留着 selection_audit.llm_candidates，
  // 那些点的详情要照实说当时发生了什么；现在的任务没有这一项，不会出现这条
  const { analyzePoint } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const task = { id: "sim_old", config_json: { algo: { type: "BO-ONLINE", bo: { llmAssist: { enabled: true } } } } };
  const point = (selectionAudit) => analyzePoint({
    id: 7, gen_index: 7, ind_index: 1, score: 0.4, params_json: { Va: 480000 },
    metrics_json: { "功率 (GW)": 0.4, _bo: { phase: "search", label: "覆盖", status: "feasible", selection_audit: selectionAudit } },
  }, task, []).strategyImpacts.find((item) => item.key === "llm");
  const injected = point({ selected_source: "覆盖", llm_candidates: 5 });
  assert.equal(injected.name, "LLM 助手 · 候选注入");
  assert.equal(injected.detail, "本步向候选池补充了 5 个大模型候选参与统一打分。");
  assert.equal(point({ selected_source: "覆盖" }), undefined);          // a search point of a run without that step
});

test("each of the closing runs says what it swaps", async () => {
  const { analyzePoint } = await import(
    pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href
  );
  const noteOf = (label) => analyzePoint({
    id: 150,
    gen_index: 46,
    ind_index: 1,
    params_json: { Va: 246000 },
    metrics_json: { _bo: { phase: "confirmation", label, status: "feasible", candidate_index: 40 } },
  }, { id: "sim_test_bo", config_json: { algo: { type: "BO-COLD", bo: {} } } }, []).roleNote;
  // the same design again is a plain repeat; with voltage as a variable the engine adds two cross-checks, one knob swapped each
  assert.match(noteOf("最佳候选复算"), /对 第 40 点 进行独立复算/);
  assert.match(noteOf("基准结构 / 候选电压"), /对 第 40 点 的交叉验证：用基准结构的几何、只换成它的电压再算一次/);
  assert.match(noteOf("候选结构 / 基准电压"), /对 第 40 点 的交叉验证：用它的结构、电压换回基准值再算一次/);
});
