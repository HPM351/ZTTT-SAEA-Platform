import { createCstTarget, quantities, unitMultiplier } from "./cstTargets.js";

const frequencyUnits = Object.keys(quantities.frequency.exponents);
const scale = (from, to) => unitMultiplier({ quantity: "frequency", sourceUnit: from, outputUnit: to });

// Legacy configs can describe a unit conversion solely by the raw unit and multiplier.
export function frequencyResultUnit(target) {
  if (!target) return null;
  const source = target.sourceFrequencyUnit || target.sourceUnit;
  const derived = frequencyUnits.find(unit => scale(source, unit) === (target.multiplier ?? 1));
  if (!derived || (target.outputUnit && target.outputUnit !== derived)) return null;
  return derived;
}

export function variableIssue(p) {
  if (!Number.isFinite(p.val)) return p.opt ? "请填写基准值" : "请核对固定值";
  if (!p.opt) return "";
  if (!Number.isFinite(p.min) || !Number.isFinite(p.max)) return "请补全上下限";
  if (p.min >= p.max) return "下限须小于上限";
  return p.val < p.min || p.val > p.max ? "基准值须在范围内" : "";
}

const pathHints = {
  power: /power|pout|功率/i,
  frequency: /fft|freq|(?:^|[_\s])ft\b|spectrum|频谱|频率/i,
  efficiency: /^eff|efficien|效率/i,
};

// Sorting suggests likely matches without assigning a result or guessing a unit.
export function resultChoices(paths, quantity, query = "") {
  const needle = query.trim().toLowerCase();
  const rank = path => (pathHints[quantity]?.test(path.split(/[\\/]/).pop()) ? 2 : 0)
    + (/^tables[\\/]/i.test(path) ? 1 : 0);
  return [...new Set(paths)].filter(p => p.toLowerCase().includes(needle))
    .sort((a, b) => rank(b) - rank(a));
}

const defaults = {
  efficiency: { path: "Tables\\1D Results\\EFF", sourceUnit: "1", outputUnit: "%" },
  power: { path: "Tables\\1D Results\\Power", sourceUnit: "W", outputUnit: "GW" },
  frequency: { path: "Tables\\1D Results\\FFT", sourceUnit: "GHz", outputUnit: "GHz" },
};

// 保留 CST 结果树中的实际拼写。即便工程只有一个含 power 的节点，也不能推断它是所需功率。
export function defaultPath(quantity, paths = []) {
  const original = defaults[quantity]?.path;
  if (!original) return "";
  const candidates = quantity === "power" ? ["Tables\\1D Results\\AVGpower", original] : [original];
  for (const path of candidates) {
    if (paths.includes(path)) return path;
    const matches = paths.filter(p => p.toLowerCase() === path.toLowerCase());
    if (matches.length === 1) return matches[0];
  }
  return original;
}

function emptyLimits() {
  return { enable: false, fluc_type: "relative", min: null, max: null,
    max_diff: null, max_fluc: null, max_side_ratio: null };
}
export function hasOtherLimits(c) {
  return ["min", "max", "max_diff", "max_side_ratio"].some(k => c?.[k] != null);
}
export const isFiltered = t => !!t.constraints?.enable && t.constraints.max_fluc != null;

// 临时关掉波动时只清本项，不扰动该指标上的上下限或其他约束。
const pausedLimits = new WeakMap();
export function toggleFluctuation(target, on) {
  if (target.extractMethod !== "time_mean" || target.mode === "display_only") return;
  const c = target.constraints ??= emptyLimits();
  if (on) {
    if (!c.enable && hasOtherLimits(c)) return; // 防止顺带启用存档里未生效的其他限制
    c.fluc_type ??= "relative";
    c.max_fluc = c.max_fluc ?? pausedLimits.get(c) ?? 5;
    c.enable = true;
  } else {
    if (c.max_fluc != null) pausedLimits.set(c, c.max_fluc);
    c.max_fluc = null;
    if (!hasOtherLimits(c)) c.enable = false;
  }
}
export function objectiveDraft(quantity, paths) {
  return { quantity, ...defaults[quantity], path: defaultPath(quantity, paths), extractMethod: "time_mean",
    constraints: { ...emptyLimits(), enable: true, max_fluc: 5 } };
}

function commonTarget(id) {
  return { id, reference_scale: 1, weight: 1, target_val: 0, tolerance: 0,
    bw_threshold: -10, bw_compare: "less", bw_freq_range: null, target_freq: null,
    freq_interp: true, require_extremum: false, extremum_type: "min", constraints: emptyLimits() };
}
export function newSimpleTarget(draft, targets, id) {
  const target = createCstTarget(draft, { targets });
  const result = { ...commonTarget(id), ...target };
  if (target.extractMethod === "time_mean" && draft.constraints) {
    result.constraints = { ...result.constraints, ...draft.constraints };
  }
  return result;
}

// 旧版简易配置可能只有标准名称，不能把端口功率等任意自定义指标当成总功率。
export function simpleQuantity(t) {
  if (t?.quantity) return t.quantity;
  if (/^效率(?: \((?:%|1)\))?$/.test(t?.name)) return "efficiency";
  if (/^功率(?: \((?:W|kW|MW|GW)\))?$/.test(t?.name)) return "power";
  return null;
}
const relativeMean = t => t?.extractMethod === "time_mean" && isFiltered(t)
  && (t.constraints.fluc_type ?? "relative") === "relative";
export function pairedQuantity(t) {
  if (!relativeMean(t)) return null;
  return { power: "efficiency", efficiency: "power" }[simpleQuantity(t)] || null;
}
export const isCompanion = t => t.mode === "constraint_only";

// 标准、完全模式只同步已经存在的联动项，不改变用户手工建立或导入的单项筛选。
const suspended = new WeakMap();
export const forgetCompanion = list => suspended.delete(list);
// 旧提取身份可能没有 quantity，且目标名允许自定义。已明确标注的配对仍可同步阈值，
// 不根据路径猜物理量，也不替未配对的旧目标添加曲线。
function legacyPair(primary, item) {
  if (!relativeMean(primary) || !relativeMean(item) || !isCompanion(item)
    || !["maximize", "minimize"].includes(primary.mode)) return false;
  const a = simpleQuantity(primary), b = simpleQuantity(item);
  const path = t => t.path?.trim().replaceAll("/", "\\").toLowerCase();
  return (!a || !b) && [a, b].every(q => !q || q === "power" || q === "efficiency")
    && path(primary) && path(item) && path(primary) !== path(item);
}
export function syncCompanion(list, primary, create, enabled = true) {
  const quantity = pairedQuantity(primary);
  const item = list.find(isCompanion);
  if (enabled && item && ((quantity && simpleQuantity(item) === quantity) || legacyPair(primary, item))) {
    item.constraints.max_fluc = primary.constraints.max_fluc;
    return item;
  }
  if (item) {
    suspended.set(list, { primary, item });
    list.splice(list.indexOf(item), 1);
  }
  // 临时切到按代算法时不发送联动目标，仍记住它属于哪个主目标。
  if (!enabled) return;
  const cached = suspended.get(list);
  const restore = cached && cached.primary === primary && !list.some(t => t.name === cached.item.name)
    && ((quantity && simpleQuantity(cached.item) === quantity) ||
        (cached.primary === primary && legacyPair(primary, cached.item)));
  if (!restore && (!quantity || !create)) return;
  suspended.delete(list);
  const result = restore ? cached.item : create(quantity);
  result.mode = "constraint_only";
  result.constraints = { ...emptyLimits(), enable: true, max_fluc: primary.constraints.max_fluc };
  list.push(result);
  return list.at(-1);
}

// 关闭的频带仅缓存在本次编辑中，不能随配置提交。切换模式时列表不变，换工程或导入整单后缓存失效。
const perList = new WeakMap();
export function simpleBandState(list) {
  if (!perList.has(list)) perList.set(list, { off: false, paused: null, index: null, selected: false });
  return perList.get(list);
}
export function emptyBand(paths, id) {
  return { ...commonTarget(id), ...defaults.frequency, path: defaultPath("frequency", paths),
    mode: "target", quantity: "frequency", extractMethod: "freq_peak", multiplier: 1,
    name: "频率 (GHz)", sourceFrequencyUnit: "GHz", target_val: null, tolerance: null };
}
