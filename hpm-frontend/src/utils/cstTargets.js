// 单位只描述 CST 返回的数字。时域 FFT 的原始频率单位为时间单位的倒数。
const scalarMethods = [
  { value: "time_mean", label: "时域均值" },
  { value: "0d_scalar", label: "零维标量" },
];
export const quantities = {
  power: { label: "功率", methods: scalarMethods, exponents: { mW: -3, W: 0, kW: 3, MW: 6, GW: 9, TW: 12 } },
  efficiency: { label: "效率", methods: scalarMethods, exponents: { "1": 0, "%": -2 } },
  frequency: {
    label: "频率",
    methods: [{ value: "freq_peak", label: "频谱主峰" }, { value: "time_fft", label: "时域信号 FFT" }],
    exponents: { Hz: 0, kHz: 3, MHz: 6, GHz: 9, THz: 12 },
  },
};

const timeUnits = { Hz: "s", kHz: "ms", MHz: "μs", GHz: "ns", THz: "ps" };
export function unitOptions(quantity, fft = false) {
  return Object.keys(quantities[quantity].exponents).map(value => ({
    value,
    label: fft ? timeUnits[value] + " → " + value
      : value === "1" ? "小数 (1)" : value,
  }));
}

export function unitMultiplier({ quantity, sourceUnit, outputUnit }) {
  const powers = quantities[quantity]?.exponents;
  if (!powers || typeof sourceUnit !== "string" || typeof outputUnit !== "string" ||
      !Object.hasOwn(powers, sourceUnit) || !Object.hasOwn(powers, outputUnit)) return null;
  return 10 ** (powers[sourceUnit] - powers[outputUnit]);
}

// 旧配置中允许十进制数值字符串。输入框清空后的 null 或空串不能被当成 0。
function sweepNumber(value) {
  if (typeof value === "number") return value;
  if (typeof value === "string" && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(value.trim())) {
    return Number(value);
  }
  return NaN;
}

export function sweepPointCount(points = 1) {
  const value = sweepNumber(points);
  return Number.isSafeInteger(value) && value > 0 ? value : 0;
}

export function sweepInputError({ paramsList, targetsList }) {
  if (!paramsList.some(p => p?.isSweep)) return "请至少选择一个扫描变量";
  const names = new Set();
  for (const p of paramsList) {
    const name = typeof p?.name === "string" && p.name.trim();
    if (!name || names.has(name)) return "扫参变量名称必须非空且唯一";
    names.add(name);
    if (p.isSweep !== undefined && typeof p.isSweep !== "boolean") return "扫描变量开关必须为开或关";
    if (!p.isSweep) {
      if (!Number.isFinite(sweepNumber(p.val))) return name + " 的固定值必须是有限数值";
      continue;
    }
    const count = sweepPointCount(p.points);
    if (!count) return name + " 的扫描点数必须为网页可精确表示的正整数";
    if (!Number.isFinite(sweepNumber(p.min))) return name + " 的起点必须是有限数值";
    if (count > 1 && !Number.isFinite(sweepNumber(p.max))) return name + " 的终点必须是有限数值";
  }
  if (!targetsList.length) return "请至少配置一个结果指标";
  names.clear();
  for (const t of targetsList) {
    const name = typeof t?.name === "string" && t.name.trim();
    if (!name || names.has(name)) return "目标名称必须非空且唯一";
    names.add(name);
    if (typeof t.path !== "string" || !t.path.trim()) return "请填写 " + name + " 的 CST 结果树路径";
    const multiplier = t.multiplier === undefined ? 1 : sweepNumber(t.multiplier);
    if (!Number.isFinite(multiplier) || !multiplier) return name + " 的量纲系数须为非零有限数";
    if (["freq_peak", "time_fft"].includes(t.extractMethod) && multiplier < 0) {
      return name + " 的频率量纲系数须为正数";
    }
  }
  return "";
}

// 显式创建时才补齐物理语义，手动目标和已有配置均不猜测单位。
export function createCstTarget(draft, { sweep, scored, targets }) {
  const { quantity, sourceUnit, outputUnit, extractMethod, target_val, tolerance, reference_scale } = draft;
  const path = draft.path?.trim();
  const multiplier = unitMultiplier(draft);
  if (!path) throw new Error("请填写当前工程的 CST 结果树路径。");
  if (!multiplier) throw new Error("请选择原始单位和结果单位。");
  if (!quantities[quantity].methods.some(m => m.value === extractMethod)) {
    throw new Error("请核对物理量与提取方式。");
  }
  const label = draft.label?.trim() || quantities[quantity].label;
  const name = label + " (" + outputUnit + ")";
  if (targets.some(t => t.name?.trim() === name)) throw new Error("已有同名目标，请为这个结果另取名称。");
  const target = { name, path, quantity, sourceUnit, outputUnit, multiplier, extractMethod };
  const frequency = quantity === "frequency";
  if (frequency) target.sourceFrequencyUnit = sourceUnit;
  if (sweep) return { ...target, display: name };
  if (frequency) {
    if (!(Number.isFinite(target_val) && target_val > 0 && Number.isFinite(tolerance) && tolerance > 0)) {
      throw new Error("请按结果单位填写本工程的目标频率和容差，两项都须大于 0。");
    }
    Object.assign(target, { mode: "target", target_val, tolerance });
  } else {
    target.mode = "maximize";
  }
  if (scored) {
    if (!Number.isFinite(reference_scale) || reference_scale <= 0) {
      throw new Error("请按结果单位填写本工程的评分基准尺，须大于 0。");
    }
    target.reference_scale = reference_scale;
  }
  return target;
}

export function editMeasurement(target, key, value) {
  if (target[key] === value) return;
  target[key] = value;
  if (!target.quantity) return;
  // 改了换算关系后不再自动声明原来的物理量和单位，保留当前真实的提取配置。
  if (value != null && Number(target.multiplier) === unitMultiplier(target) &&
      quantities[target.quantity]?.methods.some(m => m.value === target.extractMethod) &&
      (target.quantity !== "frequency" || (target.sourceFrequencyUnit === target.sourceUnit && key !== "extractMethod"))) return;
  delete target.quantity;
  delete target.sourceUnit;
  delete target.outputUnit;
}
