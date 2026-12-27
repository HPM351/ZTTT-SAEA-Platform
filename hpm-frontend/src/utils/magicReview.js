import axios from "axios";

export const base = "/api/magic";
export const labels = {
  queued: "排队中", starting: "启动中", running: "计算中", cancelling: "停止中", indexing: "整理结果",
  completed: "已完成", failed: "失败", cancelled: "已取消", incomplete: "结果不完整", interrupted: "已中断", quarantined: "已隔离",
};
export const isActive = item => !!item && ["queued", "starting", "running", "cancelling", "indexing"].includes(item.status);
export const canRetry = item => item?.origin === "generated" && !!item.task_id && item.inputs_current !== false &&
  ["failed", "cancelled", "incomplete", "interrupted"].includes(item.status);
export const fmt = (v, digits = 5) => {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  if (v === 0) return "0";
  if (Math.abs(v) < .001 || Math.abs(v) >= 1e6) return v.toExponential(digits - 1);
  return Number(v.toPrecision(digits)).toLocaleString("zh-CN", { maximumFractionDigits: 10 });
};
export const bytes = n => n > 0 ? n > 1024 ** 3 ? (n / 1024 ** 3).toFixed(2) + " GiB"
  : (n / 1024 ** 2).toFixed(1) + " MiB" : "—";
export const num = n => n?.toLocaleString("zh-CN") ?? "—";
export const runLabel = row => (row?.display_no ? "#" + row.display_no + " · " : "") + (row?.name || "");
export const relation = row => row?.source_index
  ? (row.task_id ? "来自 CST #" : "原任务已移除 · CST #") + (row.source_no ?? row.source_index) + (row.origin === "external" ? " · 手动关联" : "")
  : "外部导入";
export function requestKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), c => c.toString(16).padStart(2, "0")).join("");
}
export async function explain(error) {
  let body = error?.response?.data;
  if (body instanceof Blob) {
    try { body = JSON.parse(await body.text()); } catch { body = null; }
  }
  const msg = body?.detail || body?.message;
  if (Array.isArray(msg)) return msg.map(item => item.msg).join("，");
  return msg || (error?.code === "ERR_NETWORK" ? "本机后端暂不可用，请刷新重试" : error?.message || "操作失败");
}
export async function download(endpoint, filename, data) {
  const response = await axios({ url: base + endpoint, method: data ? "post" : "get", data, responseType: "blob" });
  const blob = response.data;
  if (!blob?.size || !/zip|csv/.test(blob.type)) throw Error("未收到所需文件，请检查后端版本");
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
// Bind every input to its CST point in the order shown before the run.
export function checkedDeckDigests(indices, reviews) {
  if (!indices.length || !Array.isArray(reviews) || indices.length !== reviews.length ||
      new Set(indices).size !== indices.length) return null;
  if (!indices.every((index, i) => {
    const row = reviews[i];
    return row?.index === index && row.review && /^[0-9a-f]{64}$/.test(row.digest);
  })) return null;
  return reviews.map(row => row.digest);
}

export function togglePoint(chosen, index) {
  return chosen.includes(index) ? chosen.filter(i => i !== index)
    : chosen.length >= 5 ? chosen : [...chosen, index];
}
export function cstWaveKeys(waves) {
  return Object.entries(waves || {}).filter(([, v]) => Array.isArray(v?.x) && Array.isArray(v?.y) &&
    v.x.length > 0 && v.x.length === v.y.length).map(([k]) => k);
}
export function metricScale(unit, series) {
  const native = { unit: unit || "", factor: 1 };
  if (!["W", "V", "A", "V/m"].includes(unit)) return native;
  let peak = 0;
  for (const s of series) {
    for (const x of s.y || []) if (Number.isFinite(x)) peak = Math.max(peak, Math.abs(x));
  }
  for (const [factor, prefix] of [[1e9, "G"], [1e6, "M"], [1e3, "k"]]) {
    if (peak >= factor) return { unit: prefix + unit, factor };
  }
  return native;
}
export function pickChannel(catalog) {
  const all = catalog?.channels || [];
  return all.find(c => ["outputpower", "netflux"].includes(c.key.toLowerCase())) || all[0];
}
export function matchChannel(item, candidates) {
  if (!item?.observable || !item.command || !item.unit) return null;
  const observation = command => (command || "").toUpperCase()
    .replace(/\s+SUFFIX\s+[A-Z0-9_$]+(?=[\s;]|$)/g, "").trim().replace(/\s+/g, " ");
  const point = /^FIELD\s/i.test(item.observable);
  // Use native identifiers, never voltage/current units or a translated label alone.
  const same = candidates.filter(c => c.observable === item.observable && c.axis === item.axis &&
    c.unit === item.unit && c.mode === item.mode && c.window === item.window &&
    observation(c.command) === observation(item.command) &&
    (!point || (item.grd_location && item.grd_location === c.grd_location)) &&
    (item.axis !== "GHz" || (c.window_ns && item.window_ns &&
      c.window_ns.every((x, i) => Math.abs(x - item.window_ns[i]) < 1e-6))));
  return same.find(c => c.key.toLowerCase() === item.key.toLowerCase()) || (same.length === 1 ? same[0] : null);
}
