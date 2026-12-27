// Use the native sample extent, never the CST reference, plot zoom or display-decimated points.
export function checkInterval(start, end, trace) {
  const empty = x => x == null || (typeof x === "string" && !x.trim());
  if (empty(start) || empty(end)) return { range: null, error: "" };
  const left = Number(start), right = Number(end);
  if (![left, right].every(Number.isFinite) || left < 0 || right <= left) {
    return { range: null, error: "起点须非负，终点须大于起点。" };
  }
  // First/last samples can fall one time step inside the nominal run (e.g. 0–60 ns).
  // The backend also checks the actual native grid and gaps for each requested interval.
  const { xmin, xmax, count } = trace;
  const margin = count > 1 ? 1.1 * (xmax - xmin) / (count - 1) : 0;
  if (count < 2 || left < xmin - margin || right > xmax + margin || left >= xmax || right <= xmin) {
    return { range: null, error: "选区超出当前通道的采样范围或采样不足，请调整起止时间。" };
  }
  return { range: { left, right }, error: "" };
}

export function brushInterval(pair, trace) {
  const lo = Math.max(trace.xmin, Math.min(...pair), 0);
  const hi = Math.min(trace.xmax, Math.max(...pair));
  if (hi <= lo) return ["", ""];
  // Keep native endpoints intact, even when the UI rounds a dragged coordinate.
  const a = lo === trace.xmin ? lo : Number(lo.toPrecision(8));
  const b = hi === trace.xmax ? hi : Number(hi.toPrecision(8));
  return a < b && a >= trace.xmin && b <= trace.xmax ? [a, b] : [lo, hi];
}

export function hasIntervalReading(row) {
  return row?.covered === true && row.count >= 2 && [row.min, row.max, row.mean].every(Number.isFinite);
}

export function reportPath(id, range) {
  const path = "/runs/" + id + "/report";
  return range ? path + "?" + new URLSearchParams({ left: range.left, right: range.right }) : path;
}
