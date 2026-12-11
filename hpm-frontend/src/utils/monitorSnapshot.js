// A WebSocket may have shown the current generation before the writer commits it.
// Keep those points, and use DB rows (including their IDs) for archived positions.
export function mergeMonitorPoints(archived, live) {
  const position = row => `${row.gen}:${row.ind}`;
  const saved = new Set(archived.map(position));
  return [...archived, ...live.filter(row => !saved.has(position(row)))];
}

export function mergeMonitorTrends(archived, liveAxis, liveSeries) {
  const saved = new Map(archived.axis.map((gen, index) => [gen, index]));
  const live = new Map(liveAxis.map((gen, index) => [gen, index]));
  const axis = [...new Set([...saved.keys(), ...live.keys()])].sort((a, b) => a - b);
  const output = { axis };
  for (const name of new Set([...Object.keys(archived), ...Object.keys(liveSeries)])) {
    if (name === "axis") continue;
    output[name] = axis.map(gen => saved.has(gen) && archived[name]
      ? archived[name][saved.get(gen)]
      : liveSeries[name]?.[live.get(gen)] ?? null);
  }
  return output;
}
