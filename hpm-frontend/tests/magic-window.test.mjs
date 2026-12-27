import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { parse } from "vue/compiler-sfc";
import { computed, effectScope, ref, shallowRef, watch } from "vue";
import { checkInterval, brushInterval, hasIntervalReading, reportPath } from "../src/utils/magicWindow.js";

const trace = { xmin: 0.00047041322748334904, xmax: 59.99979592573929, count: 127547 };
const reading = { covered: true, count: 5, min: 0, max: 9, mean: 4 };

test("区间须完整、有效且有数据，0 作为显式起点有效，参考起振时间不设下限", () => {
  for (const [a,b] of [["",""], [null,2], [3,""], [" ",2], [-1,3], [3,3], [5,4], [1,Infinity], [NaN,2], [0,61]]) {
    assert.equal(checkInterval(a,b,trace).range, null);
  }
  assert.deepEqual(checkInterval(0,60,trace).range,{ left: 0, right: 60 });
  assert.deepEqual(checkInterval(2,11,trace).range,{ left: 2, right: 11 });
  assert.deepEqual(brushInterval([17,3],trace), [3,17]);
  assert.deepEqual(brushInterval([-1,80],trace), [trace.xmin,trace.xmax]);
  assert.equal(hasIntervalReading(reading),true);
  assert.equal(hasIntervalReading({...reading, covered:false}),false);
  assert.equal(hasIntervalReading({...reading, mean:null}),false);
  assert.equal(reportPath("test",null),"/runs/test/report");
  assert.equal(reportPath("test",{left:0,right:1e-7}),"/runs/test/report?left=0&right=1e-7");
});

// Run the actual component's setup with Vue reactivity and an in-memory HTTP stub.
function setup(item, get, model = { start:ref(""), end:ref("") }, extent = trace) {
  const url = new URL("../src/components/magic/MagicTime.vue", import.meta.url);
  const code = parse(readFileSync(url, "utf8")).descriptor.scriptSetup.content.replace(/^import .*;$/gm, "");
  const run = { id: "demo", candidate:{ recorded_window_start_ns:20 }, catalog:{channels:[item]} };
  const scope = effectScope();
  let cleanup;
  const view = scope.run(() => runInNewContext(code + "\n({ start, end, selection, result, busy, reportWindow, calculate, selectAll, clear, brush })", {
    computed, ref, shallowRef, watch, checkInterval, brushInterval, hasIntervalReading, AbortController,
    defineProps: () => ({ item, run, series:[extent] }), defineModel: name => model[name],
    defineExpose(){}, onBeforeUnmount(fn){ cleanup = fn; },
    axios:{ get }, base:"/api/magic", explain:async e=>e.message,
  }));
  return { ...view, unmount() { cleanup(); scope.stop(); } };
}

test("时序无默认选区，全程只选不算，部分填写不发请求，延迟响应不能覆盖新选区", async () => {
  const requests = [];
  const view = setup({ id:"p", unit:"W", axis:"ns", group:"功率与效率" }, (url, {params,signal}) =>
    new Promise(resolve=>requests.push({url,params,signal,resolve})));
  assert.equal(view.start.value, "");
  assert.equal(view.end.value, "");
  view.start.value = 1;
  await view.calculate();
  view.selectAll();
  assert.equal(requests.length,0);
  assert.equal(view.start.value,trace.xmin);
  assert.equal(view.end.value,trace.xmax);
  const pending = view.calculate();
  assert.equal(requests[0].url,"/api/magic/runs/demo/stats");
  view.brush([11,2]);
  assert.ok(requests[0].signal.aborted);
  assert.equal(view.reportWindow.value,null);
  const current = view.calculate();
  const data = mean => ({ data: { rows:[{id:"p", ...reading,mean}] } });
  requests[1].resolve(data(2));
  await current;
  requests[0].resolve(data(6));
  await pending;
  assert.equal(view.result.value.rows[0].mean,2);
  assert.equal(reportPath("demo",view.reportWindow.value),"/runs/demo/report?left=2&right=11");
  view.end.value = 13;
  assert.equal(view.result.value,null);
  assert.equal(view.reportWindow.value,null);
  view.clear();
  assert.equal(view.busy.value,false);
});

test("只有主动计算时才对相同选区执行原始电场统计和频谱", async () => {
  const calls = [];
  const view = setup({id:"e",unit:"V/m",axis:"ns",mode:"原始",observable:"FIELD E1 @OUT"}, async (url,{params}) => {
    calls.push([url, params.left,params.right]);
    return { data:reading };
  });
  view.brush([7,15]);
  assert.equal(calls.length,0);
  await view.calculate();
  assert.deepEqual(calls,[["/api/magic/runs/demo/curve/e",7,15],["/api/magic/runs/demo/spectrum/e",7,15]]);
  view.clear();
  assert.equal(view.result.value,null);
});

test("同次仿真跨通道只继承手选时间，独立校验覆盖范围，清空和换记录不沿用", async () => {
  const draft = { start:ref(""), end:ref("") };
  const calls = [];
  const get = async (url,{params}) => {
    calls.push([url, params.left, params.right]);
    return { data:reading };
  };
  const open = (id, extent) => setup({id,axis:"ns"}, get, draft, extent);
  let view = open("voltage");
  view.brush([11,2]);
  await view.calculate();
  assert.ok(view.reportWindow.value);
  view.unmount();
  view = open("current");
  assert.deepEqual([view.start.value,view.end.value],[2,11]);
  assert.equal(view.result.value,null);
  assert.equal(view.reportWindow.value,null);
  assert.equal(calls.length,1);
  await view.calculate();
  assert.deepEqual(calls,[["/api/magic/runs/demo/curve/voltage",2,11],["/api/magic/runs/demo/curve/current",2,11]]);
  view.unmount();
  view = open("short",{...trace,xmin:5});
  assert.match(view.selection.value.error,/超出/);
  await view.calculate();
  assert.equal(calls.length,2);
  view.unmount();
  view = open("power");
  assert.deepEqual([view.start.value,view.end.value],[2,11]);
  const fresh = setup({id:"other"},get);
  assert.deepEqual([fresh.start.value,fresh.end.value],["",""]);
  view.clear();
  view.unmount();
  view = open("efficiency");
  assert.deepEqual([view.start.value,view.end.value],["",""]);
  view.selectAll();
  view.unmount();
  view = open("voltage");
  assert.deepEqual([view.start.value,view.end.value],[trace.xmin,trace.xmax]);
  assert.equal(calls.length,2);
});

test("切换时取消未完成的请求，旧通道的迟到读数不会进入新报告", async () => {
  const draft = { start:ref(0), end:ref(10) };
  let request;
  const slow = setup({id:"a"}, (_, {signal}) => new Promise(resolve=>{ request={signal,resolve}; }), draft);
  const pending = slow.calculate();
  slow.unmount();
  const next = setup({id:"b"}, async () => ({data:reading}), draft);
  assert.ok(request.signal.aborted);
  request.resolve({data:reading});
  await pending;
  assert.equal(slow.result.value,null);
  assert.equal(next.reportWindow.value,null);
  assert.deepEqual([next.start.value,next.end.value],[0,10]);
});
