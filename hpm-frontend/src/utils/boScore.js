/**
 * “得分”这个数是什么，混合 BO 和别的算法不一样。
 * 混合 BO（BO-COLD，旧任务里叫 BO-ONLINE）没有综合分：可行点记的是主目标的值，最小化目标记相反数（越大越好），
 * 同 engine/task_bo.py 的 _record_attempt；遗传算法、粒子群、旧版批次 BO 才是加权出来的综合得分，扫参没有评分。
 * 页面上凡是给这个数起名字的地方都从这里取，不写死“综合得分”。
 */
export const COLD_BO_TYPES = ["BO-COLD", "BO-ONLINE"];

export const isColdBoConfig = (config) => COLD_BO_TYPES.includes(config?.algo?.type);

// 这次混合 BO 的主目标是哪一项，取法同 engine/bo_cold.py：配置里指定了就用它，没指定先找效率、再取第一个最大 / 最小化目标
export const coldBoObjective = (config) => {
  const targets = config?.targetsList || [];
  const measured = targets.filter((t) => String(t?.path || "").trim());
  // Older records may not have saved paths for any output.
  const candidates = (measured.length ? measured : targets).filter((t) => ["maximize", "minimize"].includes(t?.mode));
  const name = config?.algo?.bo?.objective;
  if (name) return candidates.find((t) => t.name === name) || null;
  return candidates.find((t) => t.quantity === "efficiency")
    || candidates.find((t) => !t.quantity && /效率|efficien/i.test(t.name || ""))
    || candidates[0]
    || null;
};

// 主目标的名字。最小化目标后面注一句：库里的数是相反数
export const missingObjective = (config) => isColdBoConfig(config) && !!config?.algo?.bo?.objective && !coldBoObjective(config);

export const coldBoObjectiveName = (config) => {
  const chosen = coldBoObjective(config);
  if (!chosen) return "主目标";
  return chosen.mode === "minimize" ? `${chosen.name}（取相反数，越大越好）` : chosen.name;
};

// 画的是库里的数时（散点的颜色、悬浮框）这一栏叫什么：混合 BO 只有可行点有这个数
export const rawScoreLabel = (config) => (missingObjective(config) ? "存档原分（主目标失配）" : isColdBoConfig(config) ? `可行点的${coldBoObjectiveName(config)}` : "综合得分 (Score)");

// 给人看的值：混合 BO 的最小化目标在库里是相反数，表格和导出里换回真实值；别的算法、最大化目标原样
export const trueScore = (score, config) => (
  score != null && isColdBoConfig(config) && coldBoObjective(config)?.mode === "minimize" ? -score : score
);

// 显示真实值时（数据库页的表格、单点详情、导出的 Excel）这一栏的标题：混合 BO 只有可行点才有这个数，写“可行点的 + 主目标名”
// （和旁边逐点都有的指标列分开）；别的算法是综合得分
export const scoreColumnTitle = (config) => (
  missingObjective(config) ? "存档原分（主目标失配）" : isColdBoConfig(config) ? `可行点的${coldBoObjective(config)?.name || "主目标"}` : "综合得分"
);
