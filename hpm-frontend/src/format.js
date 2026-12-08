// 得分统一显示两位小数；过大或过小的数才用科学计数法，避免出现 1.98e+0 这种写法。
export function formatScore(value) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  const num = Number(value);
  if (num === 0) return "0.00";
  const abs = Math.abs(num);
  return abs >= 1000 || abs < 0.01 ? num.toExponential(2) : num.toFixed(2);
}
