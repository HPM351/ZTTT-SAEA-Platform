const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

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
  assert.ok(jumpImpact?.detail.includes("连续 4 个常规步没刷新最佳"));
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
