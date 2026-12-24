import { computed, watch, onUnmounted, ref, shallowRef } from "vue";
import axios from "axios";
import { phaseBudget, requestedSearch, compactPlan, solveTimeHint } from "./boDraft";

export function useBoPlan({ config, visible, enabled, busy, opening, build, errorText }) {
  const preview = shallowRef(null);
  const pending = ref(false);
  const issue = ref("");
  const paths = shallowRef([]);
  const pathsNote = ref("");
  const bo = computed(() => config.algo.bo);
  const local = computed(() => phaseBudget(bo.value, opening.value, config.algo.nGen));
  const maxCalls = computed(() => bo.value.maxCalls ?? null);
  const budget = computed(() => preview.value?.budget?.opening != null ? preview.value.budget : local.value);
  const short = computed(() => maxCalls.value != null && requestedSearch(maxCalls.value, budget.value) < 1);
  const compact = computed(() => short.value ? compactPlan(maxCalls.value, bo.value) : null);
  const expected = computed(() => {
    const b = budget.value;
    return b.opening + b.search + b.confirmation + b.verify_requested;
  });
  const needed = computed(() => {
    if (!/\.cst$/i.test(config.cstPath.trim())) return "先选择 CST 工程";
    if (!config.paramsList.some(p => p.opt)) return "至少选择一个可调参数";
    if (!config.targetsList.some(t => ["maximize","minimize"].includes(t.mode) && t.path?.trim())) return "请指定主目标和结果路径";
    if (config.targetsList.some(t => t.mode === "target" && ["time_fft","freq_peak"].includes(t.extractMethod)
        && (!t.path?.trim() || !(t.target_val > 0 && t.tolerance > 0)))) return "请补全频率路径、中心频率和允许偏差";
    if (!Number.isFinite(config.env.stableTime) || config.env.stableTime < 0) return "请填写起振统计起点";
    return "";
  });

  function setCap(value) {
    if (value != null && (!Number.isSafeInteger(value) || value < 1)) return;
    bo.value.maxCalls = value ?? null;
    if (value != null) {
      const n = requestedSearch(value, local.value);
      if (n >= 1) config.algo.nGen = n;
    }
  }
  function useCompact() {
    if (!compact.value) return;
    Object.assign(bo.value, compact.value);
    setCap(maxCalls.value);
  }

  let current = 0, timer, controller;
  function invalidate() {
    ++current;
    clearTimeout(timer);
    controller?.abort();
    pending.value = false;
    preview.value = null;
    issue.value = "";
  }
  async function run(sampleResult = false) {
    invalidate();
    if (!enabled.value || needed.value || busy.value) return null;
    const id = current;
    controller = new AbortController();
    pending.value = true;
    try {
      const payload = build();
      const { data } = await axios.post("/api/bo/preview", {config:payload, maxCalls:maxCalls.value,
        sampleResult: sampleResult === true}, {signal:controller.signal});
      if (current !== id) return null;
      if (!["ok","review","blocked"].includes(data?.status)) throw new Error("配置核验服务不可用");
      if (maxCalls.value != null && data.status !== "blocked" && data.budget?.search > 0) {
        config.algo.nGen = data.budget.search;
      }
      preview.value = data;
      return data;
    } catch (e) {
      if (current === id) issue.value = errorText(e, e.message || "配置核验失败");
      return null;
    } finally {
      if (current === id) pending.value = false;
    }
  }
  function queue() {
    invalidate();
    if (visible.value && enabled.value && !busy.value && !needed.value) timer = setTimeout(run, 650);
  }
  // 上限锁定时 nGen 是推导结果，不让一次核验引起第二次核验。
  watch(() => enabled.value && JSON.stringify([config.cstPath,config.projectRevision,config.taskName,
    config.env,config.paramsList,config.targetsList,{...config.algo, nGen:maxCalls.value == null ? config.algo.nGen : null}]),
    queue, {flush:"sync"});
  watch([visible,busy], ([open, waiting]) => {
    clearTimeout(timer);
    if (open && !waiting && enabled.value && !needed.value && !pending.value) timer = setTimeout(run, 350);
  });
  watch(() => visible.value && enabled.value && !busy.value && /\.cst$/i.test(config.cstPath.trim())
    ? JSON.stringify([config.cstPath, config.projectRevision]) : "", async (identity, old, cleanup) => {
    paths.value = [];
    pathsNote.value = "";
    if (!identity) return;
    const request = new AbortController();
    cleanup(() => request.abort());
    try {
      const {data} = await axios.post("/api/cst_datasets/paths", {cstPath:config.cstPath}, { signal:request.signal });
      if (!request.signal.aborted) paths.value = data.paths || [];
    } catch {
      if (!request.signal.aborted) pathsNote.value = "未读到已保存的结果树，可手填路径并在首次求解后核对。";
    }
  });
  onUnmounted(invalidate);
  const timeHint = computed(() => solveTimeHint(preview.value?.duration));
  return { preview, pending, issue, needed, maxCalls, setCap, budget, short, compact, useCompact, expected, run, queue, paths, pathsNote, timeHint };
}
