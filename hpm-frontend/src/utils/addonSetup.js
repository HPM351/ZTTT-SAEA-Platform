/**
 * 选装组件（PyTorch / 本地知识库）下载页用的纯计算：勾选联动、进度、速度。
 * 不依赖组件，方便单测。
 */

export const ADDON_ORDER = ["pytorch", "embedding"];

// 本地知识库那组要用 PyTorch：勾它就把 PyTorch 一起勾上，取消 PyTorch 就把它也取消
export const ADDON_DEPENDS = { pytorch: [], embedding: ["pytorch"] };

/** 生成一份新的勾选状态。 */
export function toggleAddon(selected, name, checked) {
  const next = { ...selected, [name]: Boolean(checked) };
  if (checked) {
    for (const dependency of ADDON_DEPENDS[name] || []) next[dependency] = true;
  } else {
    for (const other of ADDON_ORDER) {
      if ((ADDON_DEPENDS[other] || []).includes(name)) next[other] = false;
    }
  }
  return next;
}

/** 勾上的组件，按先后顺序。 */
export function chosenAddons(selected) {
  return ADDON_ORDER.filter((name) => selected[name]);
}

/** 这一组里还没装完的组件（失败或取消后重试用）。 */
export function remainingAddons(job) {
  const finished = new Set(job?.finished || []);
  return (job?.requested || []).filter((name) => !finished.has(name));
}

/** 当前这一项下到了百分之几；总数还不知道时是 0。 */
export function jobPercent(job) {
  const total = Number(job?.item_total) || 0;
  if (!total) return 0;
  return Math.max(0, Math.min(100, Math.round(((Number(job?.item_done) || 0) / total) * 100)));
}

/**
 * 按两次轮询之间的差算下载速度和剩余时间。换了文件、字节数往回走，都重新起算。
 * push(job, now) 返回 { bps, eta }：bps 是字节每秒，eta 是剩余秒数，算不出来是 null。
 */
export function createSpeedTracker() {
  let last = null;
  return {
    reset() {
      last = null;
    },
    push(job, now = Date.now()) {
      const key = `${job?.addon || ""}|${job?.detail || ""}`;
      const done = Number(job?.item_done) || 0;
      const total = Number(job?.item_total) || 0;
      if (!last || last.key !== key || done < last.done) {
        last = { key, done, now, bps: null };
        return { bps: null, eta: null };
      }
      const seconds = (now - last.now) / 1000;
      if (seconds >= 0.2) {
        const instant = (done - last.done) / seconds;
        // 前后两次取加权，免得数字一下高一下低
        last = { key, done, now, bps: last.bps == null ? instant : last.bps * 0.6 + instant * 0.4 };
      }
      const { bps } = last;
      return { bps, eta: bps > 0 && total > done ? (total - done) / bps : null };
    },
  };
}

const MB = 1024 * 1024;
const GB = 1024 * MB;

export function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value >= GB) return `${(value / GB).toFixed(2)} GB`;
  return `${(value / MB).toFixed(1)} MB`;
}

export function formatSpeed(bytesPerSecond) {
  const value = Number(bytesPerSecond);
  if (!Number.isFinite(value) || value <= 0) return "";
  return `${formatBytes(value)}/s`;
}

export function formatDuration(seconds) {
  if (seconds == null) return "";
  const value = Number(seconds);
  if (!Number.isFinite(value) || value < 0) return "";
  if (value < 60) return `${Math.max(1, Math.round(value))} 秒`;
  const minutes = Math.floor(value / 60);
  if (minutes < 60) return `${minutes} 分 ${Math.round(value - minutes * 60)} 秒`;
  const hours = Math.floor(minutes / 60);
  return `${hours} 小时 ${minutes - hours * 60} 分`;
}

/** 每个组件在进度区那一行属于哪种状态。 */
export function stepState(job, name) {
  if ((job?.finished || []).includes(name)) return "done";
  if (job?.running && job?.addon === name) return "active";
  if (!job?.running && ["error", "cancelled"].includes(job?.stage) && job?.addon === name && !job?.finished?.includes(name)) {
    return job.stage;
  }
  if (job?.stage === "done") return "done";
  return "pending";
}

export const STEP_TEXT = {
  done: "已装好",
  pending: "等待中",
  error: "没装成",
  cancelled: "已暂停",
  active: "",
};

const ACTIVE_TEXT = {
  resolving: "正在查需要哪些包",
  downloading: "正在下载",
  installing: "正在安装",
};

export function stepText(job, name) {
  const state = stepState(job, name);
  if (state === "active") return ACTIVE_TEXT[job?.stage] || "进行中";
  return STEP_TEXT[state] || "";
}
