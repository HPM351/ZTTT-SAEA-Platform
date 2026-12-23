/** CST stores unscaled curve coordinates. Scale the axis used to compute the reported scalar. */
export function waveformSeries(curve, target, name = "") {
  const method = target?.extractMethod;
  const scalesX = ["freq_peak", "time_fft", "bandwidth"].includes(method);
  const frequency = scalesX || method === "freq_point" || (!method && /freq|fft|频率|频谱|频域|带宽/i.test(name));
  const amount = Number(target?.multiplier ?? 1);
  const scale = Number.isFinite(amount) ? amount : 1;
  const label = target?.display || target?.name || name;
  const axisScale = scalesX ? scale : 1;
  const scaled = (values, factor) => Array.isArray(values)
    ? values.map(v => v == null || !Number.isFinite(Number(v)) ? null : Number(v) * factor)
    : [];
  // The source unit describes the raw frequency axis, not an extra scaling.
  // Legacy FFTs assumed ns. Native CST spectra with no metadata retain the original axis label.
  const units = ["Hz", "kHz", "MHz", "GHz", "THz"];
  const native = target?.sourceFrequencyUnit || (method === "time_fft" ? "GHz" : "CST 原单位");
  const sourceIndex = units.indexOf(native);
  const displayUnit = sourceIndex < 0 ? null : units.find((_, i) => axisScale === 10 ** (3 * (sourceIndex - i)));
  const unit = displayUnit || (axisScale === 1 ? native : native + " × " + axisScale);
  return {
    x: scaled(curve?.x, axisScale),
    y: scaled(curve?.y, scalesX ? 1 : scale),
    xName: frequency ? "频率 (" + unit + ")" : "时间 (CST 原单位)",
    yName: frequency && method !== "freq_point" ? "幅度" : label,
    frequency,
  };
}
