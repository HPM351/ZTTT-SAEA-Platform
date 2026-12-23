/**
 * Point-level role & strategy impact analysis for DataCenter inspection drawer.
 * Reads task.config_json + individual.metrics_json._bo (and non-BO metrics) to explain:
 * 1) What role this point played in its optimization run;
 * 2) How each enabled strategy affected (or did not affect) this specific point;
 * 3) Measured constraint values, GP selection audit comparison, and LLM proposal details.
 */

export const BO_PHASE_LABELS = {
  baseline: "基准点",
  sensitivity: "开局设计",
  search: "逐点选点",
  confirmation: "复核验证",
};

export const BO_STATUS_META = {
  feasible: { label: "达标", type: "success" },
  infeasible: { label: "未达标", type: "warning" },
  unavailable: { label: "指标缺失", type: "default" },
  solve_error: { label: "求解失败", type: "error" },
  interrupted: { label: "中断", type: "default" },
};

// 模块 1 的“死点救活”12-12 起在界面上叫“起振修复”。记录里存的标签没改（以前的点都是“救活”），
// 页面上显示点的来历时过一遍这里
export const boLabelDisplay = (label) => (String(label ?? "").trim() === "救活" ? "起振修复" : label || "");

const QUOTA_ROLE_LABELS = {
  explore: "探索",
  improve: "改进",
  exploit: "深挖",
  rescue: "救活",
  repair: "修正",
  jump: "换片区",
  settle: "扎根",
};

// 卡住后大模型换片区的落点：不一定排在周期名额的那一步上，没有序号，按角色认
const isJumpPoint = (quota) => quota?.role === "jump";
const isQuotaPoint = (quota) => Boolean(quota && (quota.ordinal || quota.proposer || quota.role));

const LLM_ITEM_LABELS = {
  role: "建议角色",
  reason: "大模型理由",
  diagnosis: "诊断",
  advice: "建议",
  confidence: "把握度",
  expected_freq: "预期频率 (GHz)",
  expected_eff: "预期效率 (%)",
  expected_power: "预期功率 (GW)",
  working_ratio: "工作比",
  oscillate: "预期起振",
  feasible: "预期可行",
};

export function formatConstraintMetricLabel(metric) {
  return String(metric || "")
    .replace(/_fluc_rel$/, " 波动（相对）")
    .replace(/_fluc_abs$/, " 波动（绝对）")
    .replace(/_side_ratio$/, " 带外峰值幅度比")
    .replace(/_is_extremum$/, " 是否极值点");
}

function fmtNum(val, digits = 4) {
  if (val == null || val === "") return "--";
  const n = Number(val);
  if (!Number.isFinite(n)) return String(val);
  if (Number.isInteger(n)) return String(n);
  if (Math.abs(n) >= 10000 || (Math.abs(n) > 0 && Math.abs(n) < 1e-3)) {
    return n.toExponential(2);
  }
  return String(Number(n.toPrecision(digits)));
}

function fmtPct(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "--";
  return `${Number((n * 100).toPrecision(4))}%`;
}

function fmtValue(val) {
  if (typeof val === "boolean") return val ? "是" : "否";
  if (typeof val === "number") return fmtNum(val, 5);
  if (typeof val === "string") return val;
  return JSON.stringify(val);
}

function describePointRole(bo, algoType) {
  if (!bo) {
    if (algoType === "PSO") {
      return {
        roleBadge: "粒子群探索点",
        roleNote: "由粒子群速度-位置更新公式生成的候选结构。",
      };
    }
    if (algoType === "BO") {
      return {
        roleBadge: "批次贝叶斯候选",
        roleNote: "由原批次贝叶斯代理采集函数推荐的仿真点。",
      };
    }
    if (algoType === "SWEEP") {
      return {
        roleBadge: "网格扫参采样点",
        roleNote: "按预设笛卡尔网格步长遍历生成的固定采样点。",
      };
    }
    if (algoType === "NN") {
      return {
        roleBadge: "代理微调校验点",
        roleNote: "神经网络代理筛出后送入 CST 真机校验并用于权重微调的点。",
      };
    }
    return {
      roleBadge: "遗传演化个体",
      roleNote: "由种群选择、交叉与变异算子演化生成的结构方案。",
    };
  }

  const label = String(bo.label || "").trim();
  const phase = bo.phase;
  const quota = bo.quota || bo.selection_audit?.quota;

  if (phase === "baseline") {
    return {
      roleBadge: "初始基准点",
      roleNote: "本轮优化的参考起点，用来标定初始性能与后续进带/扰动方向。",
    };
  }
  if (phase === "confirmation") {
    const targetRef = bo.candidate_index != null ? `第 ${bo.candidate_index} 点` : "当前最优候选";
    // 电压是优化变量时 3 次复算里有两次是交叉验证（同 engine/bo_cold.py 的 propose）：结构和电压各留一样、各换一样
    const crossNote = {
      "基准结构 / 候选电压": "用基准结构的几何、只换成它的电压",
      "候选结构 / 基准电压": "用它的结构、电压换回基准值",
    }[label];
    return {
      roleBadge: "末尾复核验证点",
      roleNote: crossNote
        ? `对 ${targetRef} 的交叉验证：${crossNote}再算一次，看提升来自结构还是电压。`
        : `对 ${targetRef} 进行独立复算，核验最优结果的可重复性与稳定性。`,
    };
  }
  if (phase === "sensitivity") {
    if (bo.pair) {
      return {
        roleBadge: "开局 · 联合扰动点",
        roleNote: "在开局设计阶段沿物理耦合变量对同步扰动，用于探测变量间的交互斜率。",
      };
    }
    if (label.includes("LLM") || label.includes("大模型")) {
      return {
        roleBadge: "开局 · LLM 先验设计点",
        roleNote: "由大模型结合管型几何与物理规律在开局阶段提出的先验设计点。",
      };
    }
    return {
      roleBadge: label ? `开局设计 · ${label}` : "开局铺开设计点",
      roleNote: "用于在正式选点前铺开参数空间，为 GP 代理模型建立初始响应面。",
    };
  }

  if (isQuotaPoint(quota)) {
    if (isJumpPoint(quota)) {
      return {
        roleBadge: `换片区落点 · 第 ${quota.attempt ?? "?"} 次`,
        roleNote: `连续 ${quota.stuck ?? "?"} 个常规步没刷新最佳，大模型给的新片区的点；起振并且在带内就以它为中心开一场会话。`,
      };
    }
    const qRole = QUOTA_ROLE_LABELS[quota.role] || quota.role || "建议";
    return {
      roleBadge: `大模型名额 #${quota.ordinal} · ${qRole}`,
      roleNote: `搜索阶段保留的专属名额步，绕过常规采集排序，直接仿真大模型提出的「${qRole}」候选点。`,
    };
  }
  if (bo.band) {
    const isPullIn = bo.band.kind === "pullIn";
    return {
      roleBadge: isPullIn ? "进带 · 拉入点" : "进带 · 起振修复点",
      roleNote: isPullIn
        ? "由「尽快进带」模块直接生成，将接近目标频带的活点沿敏感变量往频带内拉入。"
        : "由「尽快进带」模块直接生成，通过调整阴极与电压让频带附近的死点重新起振。",
    };
  }
  if (bo.challenger) {
    const fromLanding = bo.challenger.source === "llm";
    return {
      roleBadge: "挑战者会话里的点",
      roleNote: fromLanding
        ? `换中心会话：以第 ${bo.challenger.index} 点（大模型换片区的落点，主目标读数 ${fmtNum(bo.challenger.objective)}）为中心${bo.radius == null ? "" : `、半径 ${fmtNum(bo.radius, 6)}`} 连搜几步，这是其中的一步。`
        : `换中心会话：以第 ${bo.challenger.index} 点（读数更高但差一点可行，主目标读数 ${fmtNum(bo.challenger.objective)}）为中心${bo.radius == null ? "" : `、半径 ${fmtNum(bo.radius, 6)}`} 连搜几步，这是其中的一步。`,
    };
  }
  if (label.includes("锁频") || bo.selection_audit?.selected_source?.includes("锁频")) {
    return {
      roleBadge: "锁频投影选点",
      roleNote: "常规候选预测会偏出目标频带，由「进带后锁频」模块投影/替换为带内候选点。",
    };
  }
  if (bo.restart) {
    return {
      roleBadge: "信赖域重启探索点",
      roleNote: "信赖域收缩至下限后触发全域重启，跳出当前局部极值重新铺开搜索。",
    };
  }
  return {
    roleBadge: label ? `逐点选点 · ${label}` : "GP 约束采集选点",
    roleNote: "在信赖域候选池中由 GP 代理与约束采集函数综合评分选出的本步最优候选。",
  };
}

function buildBoStrategyImpacts(bo, boCfg, paramNames) {
  const impacts = [];
  const audit = bo.selection_audit || {};
  const quota = bo.quota || audit.quota || null;
  const chosen = audit.selected_choice || {};
  const byCoverage = audit.coverage_choice || {};
  const judge = audit.gp_judge || null;
  const label = String(bo.label || "");
  const source = String(audit.selected_source || label || "");
  const isSearch = bo.phase === "search";

  // 1. LLM 助手与搜索名额
  const llmEnabled = Boolean(boCfg?.llmAssist?.enabled);
  const quotaEnabled = Boolean(boCfg?.physics?.quota?.enabled || isQuotaPoint(quota));
  if (llmEnabled || isQuotaPoint(quota) || label.includes("LLM")) {
    if (isQuotaPoint(quota)) {
      const parts = [isJumpPoint(quota)
        ? `本点是卡住后大模型换片区的落点（第 ${quota.attempt ?? "?"} 次，之前连续 ${quota.stuck ?? "?"} 个常规步没刷新最佳${quota.ordinal ? `，同时是第 ${quota.ordinal} 个搜索名额` : ""}），直接决定本步仿真坐标。`
        : `本点占用第 ${quota.ordinal} 个搜索名额（提议者：${quota.proposer === "llm" ? "大模型" : quota.proposer || "大模型"}，定位：${QUOTA_ROLE_LABELS[quota.role] || quota.role || "建议"}），直接决定本步仿真坐标。`];
      if (quota.item?.reason) {
        parts.push(`理由：${quota.item.reason}`);
      }
      if (judge) {
        if (judge.duplicate) {
          parts.push("GP 事后对照：该点与历史已评估点重复。");
        } else {
          parts.push(
            `GP 事后对照：在候选池排名第 ${judge.rank}/${judge.pool}，估计可行概率 ${fmtPct(judge.feasible_prob)}，预测主目标 ${fmtNum(judge.predicted_objective)}（GP 原本首选为「${judge.selected_label || "常规候选"}」）。`,
          );
        }
      }
      impacts.push({
        key: "llm",
        name: isJumpPoint(quota) ? "LLM 助手 · 换片区" : "LLM 助手 · 搜索名额",
        level: "primary",
        tag: "主导本点",
        detail: parts.join(" "),
      });
    } else if (bo.phase === "sensitivity" && (label.includes("LLM") || label.includes("大模型"))) {
      impacts.push({
        key: "llm",
        name: "LLM 助手 · 开局设计",
        level: "primary",
        tag: "主导本点",
        detail: "该点属于大模型结合管型几何特征提出的开局先验设计方案。",
      });
    } else if (audit.llm_candidates > 0) {
      // 只有 12-08 清洗之前跑的旧任务，点记录里才有这一项（那时是大模型候选并进候选池统一打分）；现在的引擎不写
      impacts.push({
        key: "llm",
        name: "LLM 助手 · 候选注入",
        level: "active",
        tag: "参与筛选",
        detail: `本步向候选池补充了 ${audit.llm_candidates} 个大模型候选参与统一打分。`,
      });
    } else if (quotaEnabled) {
      impacts.push({
        key: "llm",
        name: "LLM 助手 · 搜索名额",
        level: "idle",
        tag: "本步未触发",
        detail: isSearch
          ? "本轮开启了 LLM 搜索名额，但本步未轮到名额间隔，仍由采集函数常规选点。"
          : `本点处于「${BO_PHASE_LABELS[bo.phase] || bo.phase}」阶段，不消耗搜索名额。`,
      });
    }
  }

  // 2. 模块 1 · 尽快进带
  const bandEnabled = Boolean(boCfg?.band?.enabled || bo.band || bo.band_skipped?.length);
  if (bandEnabled) {
    if (bo.band) {
      const desc =
        bo.band.kind === "pullIn"
          ? `直接生成本点（拉进带）：从第 ${bo.band.from} 点出发，将变量 ${bo.band.variable} 调整至 ${fmtNum(bo.band.position)} 以拉回目标频带。`
          : `直接生成本点（起振修复）：从第 ${bo.band.from} 点出发，将阴极调整至 ${fmtNum(bo.band.cathode_radius)} mm、电压调整至 ${fmtNum(Number(bo.band.voltage) / 1e3)} kV 尝试起振。`;
      impacts.push({
        key: "band",
        name: "模块 1 · 尽快进带",
        level: "primary",
        tag: "主导本点",
        detail: desc,
      });
    } else if (bo.band_skipped?.length) {
      impacts.push({
        key: "band",
        name: "模块 1 · 尽快进带",
        level: "active",
        tag: "尝试后跳过",
        detail: `本步尝试从第 ${bo.band_skipped.join("、")} 点出发进带，但未找到可移动的新位置，转交后续选点流程。`,
      });
    } else {
      impacts.push({
        key: "band",
        name: "模块 1 · 尽快进带",
        level: "idle",
        tag: "本步未触发",
        detail: isSearch
          ? "本轮开启了尽快进带模块；本步已有可行点或未满足进带触发条件，未接管选点。"
          : "仅在逐点选点且尚无可行点时介入，本阶段未触发。",
      });
    }
  }

  // 3. 模块 2 · 进带后锁频
  const lockEnabled = Boolean(boCfg?.lock?.enabled || source.includes("锁频"));
  if (lockEnabled) {
    if (source.includes("锁频")) {
      const parts = ["直接介入改写了本步候选：将原本预测出带的候选投影/替换为频带内候选。"];
      if (chosen.predicted_frequency != null) {
        parts.push(
          `最终选中候选预测频率 ${fmtNum(chosen.predicted_frequency)}（频率目标输出单位）、预测主目标 ${fmtNum(chosen.predicted_objective)}`,
        );
      }
      if (audit.changed_choice && byCoverage.predicted_frequency != null) {
        parts.push(
          `（若仅按覆盖选点，原本会选预测频率 ${fmtNum(byCoverage.predicted_frequency)}（频率目标输出单位）、主目标 ${fmtNum(byCoverage.predicted_objective)} 的点，两者最大归一化参数差 ${fmtNum(audit.max_normalized_parameter_difference, 3)}）。`,
        );
      }
      impacts.push({
        key: "lock",
        name: "模块 2 · 进带后锁频",
        level: "modified",
        tag: "介入改写",
        detail: parts.join(" "),
      });
    } else if (isSearch && !isQuotaPoint(quota) && !bo.band) {
      const soft = boCfg?.lock?.soft || boCfg?.lock?.softOn;
      impacts.push({
        key: "lock",
        name: "模块 2 · 进带后锁频",
        level: "idle",
        tag: "已配置",
        detail: `锁频方式为${soft ? "软限制" : "硬限制"}，最终来源为「${source || "常规候选"}」${chosen.predicted_frequency != null ? `，预测频率 ${fmtNum(chosen.predicted_frequency)}（频率目标输出单位）` : ""}。记录未标明本步是否触发锁频。`,
      });
    } else {
      impacts.push({
        key: "lock",
        name: "模块 2 · 进带后锁频",
        level: "idle",
        tag: "本步未触发",
        detail: isQuotaPoint(quota)
          ? isJumpPoint(quota)
            ? "本步是卡住后大模型换片区的落点，直接仿真，不受锁频拦截。"
            : "本步为大模型名额直通仿真，不受锁频拦截。"
          : bo.band
            ? "本步由进带模块主导，尚未进入进带后锁频阶段。"
            : "仅在逐点选点且已有可行点后介入。",
      });
    }
  }

  // 4. 挑战者机制（卡住后换中心开会话）
  const challengerEnabled = Boolean(boCfg?.trust?.challengers || bo.challenger);
  if (challengerEnabled) {
    if (bo.challenger) {
      impacts.push({
        key: "challenger",
        name: "挑战者机制",
        level: "primary",
        tag: "主导本点",
        detail: bo.challenger.source === "llm"
          ? `卡住后以大模型换片区的落点（第 ${bo.challenger.index} 点，主目标读数 ${fmtNum(bo.challenger.objective)}）为中心${bo.radius == null ? "" : `、半径 ${fmtNum(bo.radius, 6)}`} 连搜几步，在它附近继续寻优，这是其中的一步。`
          : `卡住后换中心：改以第 ${bo.challenger.index} 点（读数更高但差一点可行，主目标读数 ${fmtNum(bo.challenger.objective)}）为中心${bo.radius == null ? "" : `、半径 ${fmtNum(bo.radius, 6)}`}，在它附近继续寻优，这是其中的一步。`,
      });
    } else {
      impacts.push({
        key: "challenger",
        name: "挑战者机制",
        level: "idle",
        tag: "本步未触发",
        detail: "本步不在换中心的会话里，仍按常规中心推进。",
      });
    }
  }

  // 5. 信赖域与 GP 约束采集 (cEI / 覆盖 / 重启)
  const hasGpEval =
    bo.strategy != null ||
    bo.feasibility != null ||
    bo.prediction != null ||
    bo.radius != null ||
    audit.coverage_count != null;
  if (hasGpEval) {
    const parts = [];
    if (bo.restart) parts.push("触发信赖域全域重启步，重新铺开搜索范围。");
    if (bo.strategy) parts.push(`选点策略：${bo.strategy}`);
    if (bo.model && bo.model !== "—") parts.push(`代理模型：${bo.model}`);
    if (bo.radius != null) parts.push(`信赖域半径：${fmtNum(bo.radius, 3)}`);
    if (bo.feasibility != null) parts.push(`估计可行概率：${fmtPct(bo.feasibility)}`);
    if (bo.prediction != null) {
      const sd = bo.uncertainty != null ? ` ± ${fmtNum(bo.uncertainty, 3)}` : "";
      parts.push(`预测主目标：${fmtNum(bo.prediction)}${sd}`);
    }
    if (audit.coverage_count != null || audit.sensitivity_count != null) {
      parts.push(
        `候选池规模：覆盖 ${audit.coverage_count ?? 0} 个 + 敏感度/投影 ${audit.sensitivity_count ?? 0} 个`,
      );
    }
    if (audit.changed_choice != null && !source.includes("锁频")) {
      parts.push(
        audit.changed_choice
          ? `策略联合作用使最终选择偏离了纯覆盖候选（最大归一化参数差 ${fmtNum(audit.max_normalized_parameter_difference, 3)}）`
          : "最终选择与纯覆盖采集一致",
      );
    }
    impacts.push({
      key: "gp_trust",
      name: "信赖域与约束 EI (GP 代理)",
      level: bo.restart ? "modified" : isQuotaPoint(quota) || bo.band ? "active" : "primary",
      tag: bo.restart ? "重启扩域" : isQuotaPoint(quota) || bo.band ? "辅助评估" : "主导选点",
      detail: parts.join("；") + "。",
    });
  }

  // 6. 锚定预测
  const anchorRadius = boCfg?.anchor?.radius;
  if (anchorRadius != null || chosen.anchored != null || audit.anchored_candidates != null) {
    const anchored = chosen.anchored;
    const poolAnchored = audit.anchored_candidates;
    impacts.push({
      key: "anchor",
      name: "锚定预测",
      level: anchored ? "modified" : poolAnchored > 0 ? "active" : "idle",
      tag: anchored ? "命中锚点" : poolAnchored > 0 ? "参与候选池" : "本步未命中",
      detail: anchored
        ? `本点落在已实测锚点半径（${anchorRadius ?? "--"}）内，预测值采用了局部锚定修正${poolAnchored != null ? `（候选池共 ${poolAnchored} 个带锚候选）` : ""}。`
        : poolAnchored != null
          ? `本点未直接采用锚定预测；当前候选池中有 ${poolAnchored} 个候选命中了锚定半径。`
          : `本轮配置锚定半径 ${anchorRadius}，本步无锚定修正记录。`,
    });
  }

  // 7. 工作比约束
  const wrCfg = boCfg?.physics?.workingRatio;
  if (wrCfg?.enabled || quota?.item?.working_ratio != null) {
    const winText =
      wrCfg?.low != null && wrCfg?.high != null ? `[${wrCfg.low}, ${wrCfg.high}]` : "默认窗口";
    const scopeText = wrCfg?.throughout === false ? "仅在有可行点前生效" : "全程生效";
    const measuredWr = quota?.item?.working_ratio;
    impacts.push({
      key: "working_ratio",
      name: "工作比约束",
      level: "idle",
      tag: isSearch ? "已配置" : "本阶段未触发",
      detail:
        measuredWr != null
          ? `本轮工作比窗口 ${winText}（${scopeText}）；本点估算工作比为 ${fmtNum(measuredWr, 3)}。`
          : isSearch
            ? `本轮配置了工作比窗口 ${winText}（${scopeText}），无本步实际降分记录。`
            : `本轮配置了工作比窗口 ${winText}（${scopeText}），本阶段不参与采集打分。`,
    });
  }

  // 8. 开局联合扰动
  if (bo.pair) {
    const pairNames = bo.pair.map((idx) => paramNames?.[idx] ?? `变量#${idx}`).join(" / ");
    impacts.push({
      key: "joint_perturbation",
      name: "开局联合扰动",
      level: "primary",
      tag: "主导本点",
      detail: `在开局阶段对物理耦合变量对（${pairNames}）同步施加扰动，探测跨变量交互效应。`,
    });
  }

  return impacts;
}

// 历史任务可能完全没有这份记录，不能用当前任务的默认值补写。
export function gpTrainingRows(gp) {
  if (!gp) return [];
  const rows = [];
  const append = (label, data) => {
    if (!Number.isInteger(data?.count)) return;
    const source = {
      likelihood: "本指标边际似然估计", replicates: "同点复测方差", fixed: "手动指定",
      sparse: "样本不足，仅数值稳定", flat: "读数无变化，仅数值稳定",
    }[data.noise_source];
    const alpha = Number.isFinite(data.alpha)
      ? `，标准化噪声方差比 α = ${Number(data.alpha.toPrecision(5))}` : "";
    rows.push({ label, value: `${data.count} 个训练样本${alpha}${source ? " · " + source : ""}` });
  };
  if (gp.objective) append("主目标 · " + (gp.objective.name || "未命名"), gp.objective);
  for (const [name, info] of Object.entries(gp.constraints || {})) {
    append("约束 · " + formatConstraintMetricLabel(name), info);
  }
  if (gp.frequency && Number.isFinite(gp.frequency_sd)) {
    rows.push({ label: gp.frequency + " · 预测标准差", value: fmtNum(gp.frequency_sd, 6) });
  }
  return rows;
}

export const isRankedPoint = (row) =>
  row?.is_valid !== false && row?.score != null && Number.isFinite(Number(row.score)) &&
  row.metrics_json?._bo?.phase !== "confirmation";

export function bestRankedPoint(rows) {
  return rows.reduce((best, row) =>
    isRankedPoint(row) && (!best || Number(row.score) > Number(best.score)) ? row : best, null);
}

export function analyzePoint(row, task, allIndividuals = []) {
  if (!row) return null;
  const cfg = task?.config_json || {};
  const metrics = row.metrics_json || {};
  const bo = metrics._bo || null;
  const taskId = String(task?.id || "");

  let algoType = cfg?.algo?.type || "SAEA-GA";
  if (taskId.startsWith("sweep_")) algoType = "SWEEP";
  else if (taskId.startsWith("nn_")) algoType = "NN";

  const paramNames = Object.keys(row.params_json || {});
  const roleInfo = describePointRole(bo, algoType);
  const statusMeta = bo
    ? BO_STATUS_META[bo.status] || { label: bo.status || "未知", type: "default" }
    : row.is_valid === false
      ? { label: "无效样本", type: "warning" }
      : row.score != null
      ? { label: "已评估", type: "info" }
      : { label: "无评分", type: "default" };

  // Compute rank & best-so-far status within the task
  const scored = algoType === "SWEEP" ? [] : allIndividuals.filter(isRankedPoint);
  let rankText = "--";
  let isTopChampion = false;
  let isNewBest = false;
  if (isRankedPoint(row) && scored.length > 0) {
    const myScore = Number(row.score);
    const higher = scored.filter((item) => Number(item.score) > myScore).length;
    rankText = `第 ${higher + 1} / ${scored.length} 名`;
    isTopChampion = higher === 0;

    const myPos = allIndividuals.findIndex((item) => item.id === row.id);
    if (myPos >= 0) {
      const prior = bestRankedPoint(allIndividuals.slice(0, myPos));
      if (!prior || myScore > Number(prior.score)) {
        isNewBest = true;
      }
    }
  }

  const phaseLabel = bo
    ? BO_PHASE_LABELS[bo.phase] || bo.phase || "优化"
    : algoType === "SWEEP"
      ? "网格扫描"
      : algoType === "NN"
        ? "在线微调"
        : `第 ${row.gen_index ?? "--"} 代`;

  const boCfg = cfg?.algo?.bo || {};
  const strategyImpacts = bo
    ? buildBoStrategyImpacts(bo, boCfg, paramNames)
    : buildNonBoImpacts(row, cfg, algoType, isNewBest);

  // Constraints breakdown
  const constraintRows = [];
  if (bo?.constraints && Object.keys(bo.constraints).length > 0) {
    for (const [k, v] of Object.entries(bo.constraints)) {
      const isPercent = k.endsWith("_fluc_rel") || k.endsWith("_side_ratio");
      constraintRows.push({
        label: formatConstraintMetricLabel(k),
        value: isPercent && Number.isFinite(Number(v)) ? fmtPct(v) : fmtValue(v),
      });
    }
  }

  // LLM proposal breakdown (when quota point)
  const quota = bo?.quota || bo?.selection_audit?.quota || null;
  const llmProposalRows = [];
  if (quota?.item && typeof quota.item === "object") {
    for (const [k, v] of Object.entries(quota.item)) {
      if (k === "params" || v == null || v === "") continue;
      llmProposalRows.push({
        label: LLM_ITEM_LABELS[k] || k,
        value: fmtValue(v),
      });
    }
  }

  // GP judge breakdown (for quota points)
  const judge = bo?.selection_audit?.gp_judge || null;
  const gpJudgeRows = gpTrainingRows(bo?.selection_audit?.gp);
  if (judge && typeof judge === "object") {
    if (judge.duplicate) {
      gpJudgeRows.push({ label: "重复点判定", value: "与已评估点重复" });
    } else {
      if (judge.rank != null && judge.pool != null) {
        gpJudgeRows.push({ label: "GP 候选池名次", value: `第 ${judge.rank} / ${judge.pool} 名` });
      }
      if (judge.feasible_prob != null) {
        gpJudgeRows.push({ label: "GP 估计可行概率", value: fmtPct(judge.feasible_prob) });
      }
      if (judge.predicted_frequency != null) {
        const fsd = judge.frequency_sd != null ? ` ± ${fmtNum(judge.frequency_sd, 3)}` : "";
        gpJudgeRows.push({ label: "GP 预测频率", value: `${fmtNum(judge.predicted_frequency)}${fsd}（频率目标输出单位）` });
      }
      if (judge.predicted_objective != null) {
        const osd = judge.objective_sd != null ? ` ± ${fmtNum(judge.objective_sd, 3)}` : "";
        gpJudgeRows.push({ label: "GP 预测主目标", value: `${fmtNum(judge.predicted_objective)}${osd}` });
      }
      if (judge.selected_label) {
        gpJudgeRows.push({ label: "GP 原本会选", value: judge.selected_label });
      }
      if (judge.llm_selected != null) {
        gpJudgeRows.push({ label: "与 GP 首选一致", value: judge.llm_selected ? "是" : "否" });
      }
    }
  }

  // Display metrics (clean user-facing metrics without internal keys)
  const measuredMetrics = Object.entries(metrics)
    .filter(([k]) => k !== "_bo" && !k.includes("_fluc") && !k.includes("_side_ratio"))
    .map(([k, v]) => ({
      name: k,
      value: fmtNum(v, 4),
    }));

  const summaryBits = [`处于「${phaseLabel}」阶段`, `角色为「${roleInfo.roleBadge}」`, `状态：${statusMeta.label}`];
  if (bo?.seconds != null) summaryBits.push(`耗时 ${fmtNum(bo.seconds, 3)} 秒`);
  if (isTopChampion) summaryBits.push("本轮全局冠军");
  else if (isNewBest) summaryBits.push("当时刷新了历史最优");

  return {
    isBo: Boolean(bo),
    algoType,
    phaseLabel,
    roleBadge: roleInfo.roleBadge,
    roleNote: roleInfo.roleNote,
    statusLabel: statusMeta.label,
    statusType: statusMeta.type,
    summaryLine: summaryBits.join(" · "),
    rankText,
    isTopChampion,
    isNewBest,
    seconds: bo?.seconds != null ? `${fmtNum(bo.seconds, 3)} s` : null,
    errorText: bo?.error || null,
    strategyImpacts,
    constraintRows,
    llmProposalRows,
    gpJudgeRows,
    measuredMetrics,
  };
}

function buildNonBoImpacts(row, cfg, algoType, isNewBest) {
  const impacts = [];
  if (algoType === "SAEA-GA") {
    const ga = cfg?.algo?.ga || {};
    impacts.push({
      key: "ga",
      name: "遗传算法 (SAEA-GA)",
      level: "primary",
      tag: "主导生成",
      detail: `第 ${row.gen_index ?? "--"} 代第 ${row.ind_index ?? "--"} 号个体；交叉算子 ${ga.recCode || "xovdp"}（Pc=${ga.pc ?? 0.7}）、变异率 Pm=${ga.pm ?? 0.25}${ga.useAutoMut ? "（自适应分段变异）" : "（固定变异）"}。`,
    });
  } else if (algoType === "PSO") {
    const pso = cfg?.algo?.pso || {};
    impacts.push({
      key: "pso",
      name: "粒子群优化 (PSO)",
      level: "primary",
      tag: "主导生成",
      detail: `第 ${row.gen_index ?? "--"} 轮粒子位置；惯性权重 w=${pso.w ?? 0.8}，认知/社会因子 c1=${pso.c1 ?? 1.5} / c2=${pso.c2 ?? 1.5}。`,
    });
  } else if (algoType === "BO") {
    const bo = cfg?.algo?.bo || {};
    impacts.push({
      key: "bo_batch",
      name: "原批次贝叶斯优化 (BO)",
      level: "primary",
      tag: "主导生成",
      detail: bo.useAutoAcq
        ? "采用自适应两段式采集策略（前半程 LCB 探索、后半程 EI 收敛）。"
        : `采用固定采集函数 ${bo.acqFunc || "EI"}（kappa=${bo.kappa ?? 2.5}, xi=${bo.xi ?? 0.01}）。`,
    });
  } else if (algoType === "SWEEP") {
    impacts.push({
      key: "sweep",
      name: "网格遍历扫参",
      level: "primary",
      tag: "网格点",
      detail: `按预设扫描维度笛卡尔积顺序生成的第 ${row.ind_index ?? row.gen_index ?? "--"} 个网格点。`,
    });
  } else if (algoType === "NN") {
    impacts.push({
      key: "nn",
      name: "神经网络在线微调",
      level: "primary",
      tag: "真机校验",
      detail: "由神经网络代理模型初筛出的高分个体，经 CST 真机校验后回写数据库并用于更新代理权重。",
    });
  }

  if (isNewBest) {
    impacts.push({
      key: "progress",
      name: "收敛贡献",
      level: "modified",
      tag: "刷新最优",
      detail: "该点在产出时刻刷新了本轮任务的历史最优。",
    });
  }

  return impacts;
}
