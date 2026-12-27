// 页面偏好与模型配置分开。导入只接受配置字段，绝不复用上一任务的执行态。
export const modes = [
  { label: "简易模式", value: "simple" },
  { label: "标准模式", value: "standard" },
  { label: "完全模式", value: "full" },
];
const pref = "hpm.bo.editor.mode";
export function loadMode() {
  try {
    const value = localStorage.getItem(pref);
    if (modes.some(m => m.value === value)) return value;
  } catch { /* 浏览器禁用本地存储 */ }
  return "simple";
}
export function saveMode(value) {
  try { localStorage.setItem(pref, value); } catch { /* 仅会话内生效 */ }
}

const object = v => v && typeof v === "object" && !Array.isArray(v);
const text = v => typeof v === "string" && !!v.trim();
const check = (condition, message) => { if (!condition) throw new Error(message); };
const denied = /^(?:__proto__|prototype|constructor|api_?key|access_?token|password|secret|authorization)$/i;
const keys = new Set(("acqFunc useAutoAcq kappa xi objective frequencyMetric gpAlpha perturbation " +
  "confirmationMode confirmationCount hybridRandom jointPerturbation physics band lock anchor trust roles roleMode " +
  "cavities customRoles centeredSlot slotParameters parameterDecimals discernible reuse seed llmAssist maxCalls").split(" "));

// 外部报告只用于查出矛盾。通过这里以后仍须用当前工程和本机历史库重新核验。
function checkEnvelope(doc, data) {
  const wrapped = doc !== data;
  const pending = wrapped && doc.status === "pending_baseline";
  const absentOrEmpty = value => value === undefined || (Array.isArray(value) && value.length === 0);
  if (wrapped) check(!doc.algo && doc.status !== undefined && data.report === undefined,
    "请导入正式导出的配置单。");
  for (const record of wrapped ? [doc, data] : [data]) {
    check((record.status === undefined || ["ready_for_review","ok","success"].includes(record.status)
        || (record === doc && pending))
      && !record.draft_id && !record.draft && absentOrEmpty(record.questions) && absentOrEmpty(record.errors),
    "这份草稿尚未通过核验，请让外部 Agent 完成核验和导出后再导入。");
  }
  if (!pending && doc.report === undefined) return;
  const report = doc.report;
  const validPending = pending && report?.status === "review" && report.needs_baseline_check === true
    && report.results?.status === "missing" && absentOrEmpty(report.results.missing)
    && Array.isArray(report.warnings) && report.warnings.length === 1 && text(report.warnings[0])
    && object(report.project) && object(report.history) && object(report.budget)
    && typeof data.algo.bo.reuse?.enabled === "boolean"
    && Number.isSafeInteger(report.budget.upper_bound) && Number.isSafeInteger(report.budget.reserved_total)
    && report.budget.search === data.algo.nGen && report.budget.limit === data.algo.bo.maxCalls
    && data.algo.type === "BO-COLD";
  check(object(report) && absentOrEmpty(report.errors) && absentOrEmpty(report.questions)
    && (validPending || (!pending && report.status === "ok" && !report.needs_baseline_check
    && absentOrEmpty(report.warnings) && (report.results === undefined ||
      (object(report.results) && report.results.status === "ok" && absentOrEmpty(report.results.missing))))),
  "随附的核验报告未通过，请重新核验和导出。");
  if (report.project !== undefined) check(object(report.project) && report.project.revision === data.projectRevision,
    "核验报告与配置的工程摘要不一致，请重新导出。");
  if (report.history !== undefined && data.algo.bo.reuse?.enabled !== undefined) {
    const {history} = report;
    check(object(history) && (data.algo.bo.reuse.enabled
      ? history.status === "ok" && Number.isSafeInteger(history.usable) && history.usable > 0
      : history.status === "disabled" && (history.usable === undefined || history.usable === 0)),
    "核验报告与历史复用设置不一致，请重新导出。");
  }
  const budget = report.budget;
  if (budget === undefined) return;
  const limit = data.algo.bo.maxCalls;
  check(object(budget) && (budget.limit === undefined || budget.limit === limit)
    && (budget.search === undefined || budget.search === data.algo.nGen)
    && ["upper_bound","reserved_total"].every(k => budget[k] === undefined ||
      (Number.isSafeInteger(budget[k]) && budget[k] > 0 && (limit == null || budget[k] <= limit)))
    && (budget.upper_bound == null || budget.reserved_total == null || budget.upper_bound <= budget.reserved_total),
  "核验报告与配置的仿真预算不一致，请重新导出。");
}

// 在编辑器回填旧版默认值之前检查类型，避免 "false" 被当成启用、字符串数字被替换为默认值。
function checkFields(options, flags, numbers = []) {
  if (options == null) return;
  check(object(options), "请检查 BO 选项格式。");
  for (const key of flags) {
    check(options[key] === undefined || typeof options[key] === "boolean", key + " 开关必须是布尔值。");
  }
  for (const key of numbers) {
    check(options[key] == null || Number.isFinite(options[key]), key + " 必须是有限数值。");
  }
}

function checkStrategy(bo) {
  checkFields(bo, ["centeredSlot"], ["perturbation","discernible"]);
  for (const key of ["jointPerturbation", "useAutoAcq"]) {
    check(bo[key] == null || typeof bo[key] === "boolean", key + " 开关必须是布尔值。");
  }
  const {llmAssist:llm, physics, band, lock, trust, anchor, reuse} = bo;
  for (const section of ["physics","roles","slotParameters"]) {
    check(bo[section] == null || object(bo[section]), "请检查 BO 设置 " + section + " 的格式。");
  }
  checkFields(llm, ["enabled","precheck","report"]);
  checkFields(llm?.warmStart, ["afterSpread","archive"]);
  checkFields(llm?.quota, []);
  for (const section of [llm?.warmStart,llm?.quota]) {
    for (const key of ["maxTokens","timeout"]) {
      check(section?.[key] == null || (Number.isSafeInteger(section[key]) && section[key] > 0),
        "大模型 " + key + " 必须为正整数。");
    }
  }
  checkFields(reuse, ["enabled"]);
  checkFields(band, ["enabled","pullIn","rescue"], ["reach","ratio"]);
  checkFields(lock, ["enabled","restartFree"], ["margin"]);
  checkFields(trust, ["challengers","shrink"], ["margin"]);
  checkFields(anchor, [], ["radius"]);
  const ratio = physics?.workingRatio, quota = physics?.quota;
  if (ratio !== false) checkFields(ratio, ["enabled","throughout"], ["low","high","multiplier","rA","rC","b","n","f0"]);
  if (quota !== false) checkFields(quota, ["enabled"]);
  if (quota) check(llm?.enabled === true && quota.count != null && quota.enabled !== false,
    "搜索名额须启用 LLM 并提供名额数量。");
  check(lock?.soft == null || typeof lock.soft === "boolean" || (Number.isFinite(lock.soft) && lock.soft >= 0),
    "锁频软限制须为开关或非负数。");
  check(band?.sigma == null || (Array.isArray(band.sigma) && band.sigma.length === 2 && band.sigma.every(Number.isFinite)),
    "起振修复系数须为两个有效数值。");
  check((band?.reach == null || band.reach > 0) && (bo.discernible == null || bo.discernible > 0)
    && (anchor?.radius == null || anchor.radius > 0), "进带距离、可辨影响门槛和锚定半径须为正数或留空。");
  for (const [name,value] of [["开局建议数",llm?.warmStart?.count],["搜索名额",quota?.count],
    ["名额间隔",quota?.every],["挑战者步数",trust?.steps]]) {
    check(value == null || (Number.isSafeInteger(value) && value > 0), name + " 必须为正整数。");
  }
  check(!llm?.enabled || llm.warmStart?.count == null || llm.warmStart.count <= (bo.hybridRandom ?? 10),
    "LLM 开局建议数不能超过铺开名额。");
  check(reuse?.verify == null || (Number.isInteger(reuse.verify) && reuse.verify >= 0 && reuse.verify <= 12
    && (reuse.enabled !== false || reuse.verify === 0)), "复验次数须为 0 到 12 的整数，关闭历史复用后不能安排复验。");
}

function checkCompanion(targets, objective) {
  const peers = targets.filter(t => t.mode === "constraint_only");
  if (!peers.length) return;
  const primary = targets.find(t => t.name === objective && ["maximize","minimize"].includes(t.mode));
  const peer = peers[0];
  const path = t => t.path.trim().replaceAll("/", "\\").toLowerCase();
  check(peers.length === 1 && primary && path(primary) !== path(peer)
    && (!primary.quantity || primary.quantity !== peer.quantity), "联动筛选必须指定主目标，并为功率和效率选择不同曲线。");
  check([primary, peer].every(t => (t.extractMethod ?? "time_mean") === "time_mean" &&
    t.constraints?.enable && (t.constraints.fluc_type ?? "relative") === "relative" && t.constraints.max_fluc != null)
    && primary.constraints.max_fluc === peer.constraints.max_fluc, "功率和效率联动时须共用同一相对波动上限。");
}

export function batchConfigIssue({ paramsList, targetsList, algo }) {
  if (algo.type === "SAEA-GA" && algo.nPop < 2) return "遗传算法每代至少需要两个个体。";
  const scored = targetsList.filter(t => t.mode !== "display_only");
  if (!scored.length) return "请至少配置一个参与计分的目标。";
  for (const t of scored) {
    const label = t.name || "未命名目标";
    if (!text(t.path)) return "请为「" + label + "」填写结果树路径。";
    if (t.extractMethod === "freq_point" && !Number.isFinite(t.target_freq))
      return "请为「" + label + "」填写查询频率。";
    const limits = t.constraints;
    if (t.mode === "target" && limits?.enable && limits.max_diff != null && limits.max_diff < t.tolerance)
      return "「" + label + "」的最大偏离不能小于目标容差。";
  }
  if (!["SAEA-GA", "PSO"].includes(algo.type) || !text(algo.injectJson)) return "";
  let data;
  try { data = JSON.parse(algo.injectJson); }
  catch { return "初始值 JSON 格式有误，请核对后再开始。"; }
  if (!object(data) || !Object.keys(data).length) return "初始值请填写包含优化变量的 JSON 对象，或留空。";
  for (const [name, value] of Object.entries(data)) {
    const param = paramsList.find(p => p.opt && p.name === name);
    if (!param) return "初始值中的「" + name + "」未勾选为优化变量。";
    if (!Number.isFinite(value) || value < param.min || value > param.max)
      return "「" + name + "」的初始值必须是优化范围内的数值。";
  }
  return "";
}

export function parseBoDraft(raw) {
  check(typeof raw === "string" && raw.length <= 2 * 1024 * 1024, "配置超过 2 MB，请仅导入配置单。");
  let doc;
  try {
    doc = JSON.parse(raw.replace(/^\uFEFF/, ""), (key, value) => {
      if (denied.test(key) || (typeof value === "number" && !Number.isFinite(value)))
        throw new Error("检测到不允许的字段或数值，请检查 " + key);
      return value;
    });
  } catch (e) {
    if (e instanceof SyntaxError) throw new Error("无法解析 JSON，请检查文件格式。");
    throw e;
  }
  check(object(doc), "请选择联合优化配置 JSON。");
  const data = doc.config === undefined ? doc : doc.config;
  check(object(data), "请检查 config 对象格式。");
  const { cstPath, projectRevision, taskName, env, paramsList, targetsList, algo } = data;
  check(!data.configType || data.configType === "optimization", "仅支持联合优化配置。");
  check(["BO-COLD", "BO-ONLINE"].includes(algo?.type) && object(algo.bo), "请选择混合 BO 配置，扫参或单个设计点不能作为配置导入。");
  checkEnvelope(doc, data);
  check(text(taskName) && text(cstPath) && /\.cst$/i.test(cstPath.trim()) &&
    /^(?:[a-z]:[\\/]|\/(?!\/))/i.test(cstPath.trim()), "请提供任务名及本机 .cst 工程绝对路径。");
  check(typeof projectRevision === "string" && /^[a-f0-9]{64}$/i.test(projectRevision),
    "缺少有效工程摘要，请重新读取源工程后导出配置，避免误用同名工程。");
  check(Number.isFinite(env?.stableTime) && env.stableTime >= 0 && (env.useStableTime === undefined || env.useStableTime === true),
    "必须明确填写非负的起振统计起点。");
  check(["solverTimeout","pollInterval"].every(k => env[k] === undefined || (Number.isFinite(env[k]) && env[k] > 0)),
    "求解超时和轮询间隔必须是正数。");
  check(Number.isSafeInteger(algo.nGen) && algo.nGen > 0 && Number.isSafeInteger(algo.nPop) && algo.nPop > 0, "算法的逐点次数或规模无效。");
  check(Array.isArray(paramsList) && paramsList.some(p => p?.opt === true) &&
    paramsList.every(p => text(p?.name) && typeof p.opt === "boolean" && [p.min,p.max,p.val].every(Number.isFinite)
      && (!p.opt || (p.min < p.max && p.min <= p.val && p.val <= p.max))), "请检查变量、基准值和允许范围。");
  check(new Set(paramsList.map(p => p.name.trim())).size === paramsList.length, "参数名重复。");
  check(Array.isArray(targetsList) && targetsList.length && targetsList.every(t =>
    text(t?.name) && text(t.path) && ["maximize","minimize","target","display_only","constraint_only"].includes(t.mode)), "请检查各项目标与结果路径。");
  for (const target of targetsList) {
    checkFields(target, ["freq_interp","require_extremum"], ["multiplier","target_val","tolerance"]);
    const c = target.constraints;
    checkFields(c, ["enable"], ["min","max","max_diff","max_fluc","max_side_ratio"]);
    check(c?.max_fluc == null || (c.max_fluc >= 0 && ["relative","absolute"].includes(c.fluc_type ?? "relative")),
      "请检查波动上限及波动类型。");
  }
  const bo = { ...algo.bo };
  delete bo.precheckDecision;
  delete bo.precheckId;
  const unknown = Object.keys(bo).filter(k => !keys.has(k));
  check(!unknown.length, "当前版本无法识别这些 BO 字段，请先核对：" + unknown.join("、"));
  check(bo.maxCalls == null || (Number.isSafeInteger(bo.maxCalls) && bo.maxCalls > 0), "总仿真次数上限必须为正整数。");
  check(bo.roleMode == null || bo.roleMode === "project", "无法识别物理角色模式。");
  check(bo.hybridRandom == null || (Number.isSafeInteger(bo.hybridRandom) && bo.hybridRandom >= 1), "开局铺开点数必须为正整数。");
  check(bo.confirmationMode == null || ["magic", "off"].includes(bo.confirmationMode), "末尾复核方式无效。");
  check(!bo.confirmationMode || (bo.confirmationCount ?? 0) === 0, "不能同时配置 MAGIC 与旧版 CST 复算次数。");
  check(bo.confirmationCount == null || (Number.isInteger(bo.confirmationCount) && bo.confirmationCount >= 0 && bo.confirmationCount <= 3), "末尾复算次数须为 0 至 3 的整数。");
  check(bo.seed == null || (Number.isInteger(bo.seed) && bo.seed >= 0 && bo.seed < 2**32), "请核对随机种子。");
  check(bo.parameterDecimals == null || bo.parameterDecimals === 2, "参数精度只支持保留两位小数或沿用工程精度。");
  check(bo.cavities == null || (Number.isSafeInteger(bo.cavities) && bo.cavities >= 2 && bo.cavities % 2 === 0), "腔数须为正偶数。");
  checkStrategy(bo);
  checkCompanion(targetsList, bo.objective);
  check(bo.customRoles == null || (Array.isArray(bo.customRoles) && bo.customRoles.length <= 12 && bo.customRoles.every(object)), "自定义角色最多填写 12 条。");
  check(bo.gpAlpha == null || (Number.isFinite(bo.gpAlpha) && bo.gpAlpha > 0), "GP 噪声须为正数或留空。");
  const { nGen, nPop } = algo;
  check(data.projectParameterStamp == null || /^[a-f0-9]{64}$/.test(data.projectParameterStamp), "工程参数摘要无效。");
  return { configType: "optimization", cstPath: cstPath.trim(), projectRevision, taskName, env, paramsList, targetsList,
    ...(data.projectParameterStamp ? {projectParameterStamp: data.projectParameterStamp} : {}),
    algo: { type: "BO-COLD", nGen, nPop, bo } };
}

export function solveTimeHint(timing) {
  if (!timing?.samples || !(timing.seconds > 0) || !(timing.median_seconds > 0)) return "";
  const mins = Math.ceil(timing.seconds / 60);
  const hours = Math.floor(mins / 60);
  const span = [hours && hours + " 小时", mins % 60 && mins % 60 + " 分钟"].filter(Boolean).join(" ");
  return `建议至少预留 ${span}。按同工程 ${timing.samples} 次历史求解的中位耗时 ${Math.round(timing.median_seconds)} 秒、${timing.calls} 次估算，仅计求解时间。`;
}

export const phaseBudget = (bo, opening, search) => ({
  opening,
  search,
  confirmation: 0,
  verify_requested: bo.reuse?.enabled === false ? 0 : (bo.reuse?.verify ?? 0),
});
export function requestedSearch(max, plan) {
  if (max == null) return plan.search;
  return max - plan.opening - plan.confirmation - plan.verify_requested;
}
export function compactPlan(max, bo) {
  const verify = bo.reuse?.enabled === false ? 0 : (bo.reuse?.verify ?? 0);
  if (!Number.isSafeInteger(max) || max < 3 + verify) return null;
  const hybridRandom = Math.min(bo.hybridRandom, Math.max(1, Math.floor((max - verify - 1) / 2)));
  return { hybridRandom, confirmationMode: "off", confirmationCount: 0, jointPerturbation: false };
}

export function advancedNotes(bo) {
  const notes = [];
  if (bo.llmAssist.enabled) notes.push("LLM 已开启，调用可能产生费用");
  if (bo.physics.workingRatio.enabled) notes.push("工作比约束");
  if (bo.band.enabled && bo.band.rescue) notes.push("起振修复");
  if (bo.lock.softOn || bo.lock.restartFree || bo.lock.margin != null) notes.push("自定义锁频");
  if (bo.centeredSlot) notes.push("耦合缝联动");
  if (bo.parameterDecimals === 2) notes.push("参数保留两位小数");
  if (bo.seed !== 7) notes.push("种子 " + bo.seed);
  if (bo.gpAlpha != null) notes.push("GP α " + bo.gpAlpha);
  if (bo.anchor.radius != null) notes.push("预测锚定");
  if (bo.discernible != null || bo.band.reach != null || bo.band.ratio !== 1.05 ||
      String(bo.band.sigma) !== "0.85,3.83") notes.push("自定义进带阈值");
  if (!bo.trust.challengers || bo.trust.margin !== 15 || bo.trust.steps != null) notes.push("自定义换点策略");
  if (bo.perturbation != null && bo.perturbation !== 0.1) notes.push("自定义扰动比例");
  if (Object.values(bo.roles).some(Boolean) || bo.cavities || bo.customRoles.length) notes.push("指定物理角色或腔数");
  return notes;
}

const titles = {
  enabled:"启用", pullIn:"主动进带", rescue:"起振修复", ratio:"判别倍率", sigma:"阈值", reach:"进带距离",
  precheck:"开跑前体检", report:"收尾复盘", quota:"名额", warmStart:"开局建议", count:"点数", verify:"复验次数",
  workingRatio:"工作比约束", throughout:"全程生效", low:"下限", high:"上限", margin:"余量", restartFree:"重启时解除",
  softOn:"软限制", soft:"软限制范围", challengers:"更换中心", steps:"步数", radius:"半径",
  enable:"启用约束", min:"下限", max:"上限", max_diff:"允许差值", max_fluc:"允许波动", max_side_ratio:"旁峰比",
  fluc_type:"波动类型", weight:"权重", reference_scale:"评分尺度", bw_threshold:"带宽阈值", bw_compare:"带宽条件",
  bw_freq_range:"频率范围", target_freq:"指定频率", freq_interp:"频率插值", require_extremum:"要求极值", extremum_type:"极值类型",
};
function show(v) {
  if (v == null) return "默认";
  if (typeof v === "boolean") return v ? "开" : "关";
  if (Array.isArray(v)) return v.map(show).join("、") || "无";
  if (object(v)) return Object.keys(v).sort().map(k => (titles[k] || k) + " " + show(v[k])).join(" · ") || "无";
  return String(v);
}
function metric(t) {
  const {name, path, mode, target_val, tolerance, multiplier, extractMethod, sourceFrequencyUnit, constraints, ...rest} = t;
  const goal = {maximize:"越高越好", minimize:"越低越好", target:target_val + " ± " + tolerance, display_only:"仅展示",constraint_only:"只检查波动"}[mode];
  const extract = {time_mean:"时域均值", freq_peak:"频谱主峰", time_fft:"时域 FFT"}[extractMethod] || extractMethod;
  const {enable, max_fluc, fluc_type, ...other} = constraints || {};
  const absolute = fluc_type === "absolute";
  const unit = rest.outputUnit === "%" || (!rest.outputUnit && name?.endsWith("(%)")) ? "个百分点" : rest.outputUnit || "结果单位";
  const fluctuation = extractMethod === "time_mean" && mode !== "display_only"
    ? (enable && max_fluc != null ? (absolute ? "绝对波动 ≤ " : "相对波动 ≤ ") + max_fluc + (absolute ? " " + unit : "%") : "波动不限")
    : null;
  const limits = Object.entries(other).filter(([,v])=>v!=null);
  return [goal, extract, fluctuation, sourceFrequencyUnit && "源单位 " + sourceFrequencyUnit, "倍率 " + (multiplier ?? 1), path,
    enable && limits.length > 0 && show(Object.fromEntries(limits)), show(rest)].filter(Boolean).join(" · ");
}
export function compareDraft(current, incoming) {
  const rows = [];
  const add = (label, a, b, always = false) => {
    if (always || show(a) !== show(b)) rows.push({label, before: show(a), after: show(b), changed: show(a) !== show(b)});
  };
  add("工程", current.cstPath || "未选择", incoming.cstPath, true);
  add("任务名", current.taskName, incoming.taskName);
  add("起振统计起点",current.env.stableTime ?? "未填写",incoming.env.stableTime,true);
  add("超时 / 轮询 (秒)",[current.env.solverTimeout,current.env.pollInterval],[incoming.env.solverTimeout,incoming.env.pollInterval]);
  add("驱动算法",current.algo.type,incoming.algo.type);
  const from = current.algo.bo, to = incoming.algo.bo;
  add("主目标",from.objective,to.objective,true);
  add("总仿真次数上限",from.maxCalls ?? "按阶段合计",to.maxCalls ?? "按阶段合计",true);
  add("逐点搜索",current.algo.nGen,incoming.algo.nGen,true);
  add("内置大模型",from.llmAssist.enabled,to.llmAssist.enabled,true);
  const labels = { hybridRandom:"开局铺开",jointPerturbation:"联合扰动",reuse:"历史复用",centeredSlot:"耦合缝居中",
    perturbation:"扰动比例",slotParameters:"耦合缝参数",roleMode:"角色映射",cavities:"腔数",anchor:"预测锚定",discernible:"可辨识差值",
    band:"进带",lock:"锁频",trust:"换点策略",roles:"角色",physics:"物理设置",seed:"随机种子",gpAlpha:"GP 噪声",
    llmAssist:"内置模型选项",parameterDecimals:"参数精度",frequencyMetric:"频率指标", customRoles:"自定义角色" };
  for (const k of new Set([...Object.keys(from), ...Object.keys(to)])) {
    if (["objective","maxCalls","confirmationMode","confirmationCount","acqFunc","kappa","xi","useAutoAcq"].includes(k)) continue;
    if (k === "llmAssist" && !from[k].enabled && !to[k].enabled) continue;
    if (object(from[k]) && object(to[k])) {
      for (const sub of new Set([...Object.keys(from[k]), ...Object.keys(to[k])])) {
        if (k !== "llmAssist" || sub !== "enabled") add((labels[k] || k) + " · " + (titles[sub] || sub),from[k][sub],to[k][sub]);
      }
    } else add(labels[k] || k,from[k],to[k]);
  }
  const compare = (label, key, describe) => {
    const lookup = list => new Map(list.map(({id,...r})=>[r.name,describe(r)]));
    const a=lookup(current[key]),b=lookup(incoming[key]);
    for (const name of new Set([...a.keys(),...b.keys()])) add(label+name,a.get(name) ?? "无",b.get(name) ?? "无");
  };
  compare("指标 · ","targetsList",metric);
  const order = list => list.filter(p => p.opt).map(p => p.name).join(" → ");
  add("变量坐标顺序", order(current.paramsList), order(incoming.paramsList));
  compare("变量 · ","paramsList",p=>p.opt ? p.val+"  ["+p.min+", "+p.max+"]" : "固定 "+p.val);
  return rows;
}
