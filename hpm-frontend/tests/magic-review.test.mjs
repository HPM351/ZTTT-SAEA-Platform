import test from "node:test";
import assert from "node:assert/strict";
import { familyName, checkedDeckDigests, cstWaveKeys, togglePoint, matchChannel, metricScale, isActive, canRetry, relation, pickChannel } from "../src/utils/magicReview.js";

test("十二腔型号显示为 A12，旧记录沿用原始标识", () => {
  assert.equal(familyName("a12"), "A12");
  assert.equal(familyName("ctx12"), "A12");
  assert.equal(familyName("CTX12"), "A12");
  assert.equal(familyName("a8"), "A8");
});

test("提交要求所有选点按点击顺序具有本次核对单和完整输入摘要", () => {
  const a = { index: 3, digest: "a".repeat(64), review: { alerts: [] } };
  const b = { index: 1, digest: "b".repeat(64), review: { alerts: ["探针缺失"] } };
  assert.deepEqual(checkedDeckDigests([3, 1], [a, b]), [a.digest, b.digest]);
  assert.equal(checkedDeckDigests([], []), null);
  assert.equal(checkedDeckDigests([1, 3], [a, b]), null);
  assert.equal(checkedDeckDigests([3, 3], [a, a]), null);
  assert.equal(checkedDeckDigests([3, 1], [a]), null);
  assert.equal(checkedDeckDigests([3], [{ ...a, digest: "short" }]), null);
  assert.equal(checkedDeckDigests([3], [{ ...a, review: undefined }]), null);
});

test("旧版生成文件仍可查看，但不能原样投递给本机求解器", () => {
  const row = { origin: "generated", task_id: "t", status: "failed" };
  assert.equal(canRetry({ ...row, inputs_current: true }), true);
  assert.equal(canRetry({ ...row, inputs_current: false }), false);
});

test("未持久化波形的 CST 点仍可显示读数和已关联的复核记录", () => {
  assert.deepEqual(cstWaveKeys(null), []);
  assert.deepEqual(cstWaveKeys({}), []);
  assert.deepEqual(cstWaveKeys({ empty: {x:[],y:[]}, bad:{x:[1,2],y:[3]}, missing:null, ok:{x:[0,1],y:[1,2]} }), ["ok"]);
});

test("选点顺序以点击为准，取消后重选排末尾，同批最多五点", () => {
  let selected = [];
  for (const n of [5,2,9,2,7,1,2,3]) selected = togglePoint(selected, n);
  assert.deepEqual(selected, [5,9,7,1,2]);
  assert.deepEqual(togglePoint(selected, 9), [5,7,1,2]);
  assert.deepEqual(selected, [5,9,7,1,2]);
});

test("相同原始观测与处理方式可叠图，缺少命令、不同过滤和单位时不配对", () => {
  const a = { observable: "FIELD_POWER S.DA @OUTPUT_PLANE", key: "OutputPower", unit: "W", mode: "滤波", axis: "ns",
    command: "OBSERVE FIELD_POWER S.DA output_plane FILTER STEP rf_period SUFFIX OutputPower DUMP;" };
  const b = { ...a, key: "MeanOutputPower", command: a.command.replace("OutputPower", "MeanOutputPower") };
  assert.equal(matchChannel(a,[b,a]), a);
  assert.equal(matchChannel(a,[b]), b);
  assert.equal(matchChannel(a,[{...b, unit:"MW"}]), null);
  assert.equal(matchChannel(a,[{...b, command:b.command.replace("rf_period", "dt")}]), null);
  assert.equal(matchChannel({...a,command:""},[{...a,command:""}]), null);
  assert.equal(matchChannel(a,[{...a,observable:"FIELD_POWER E.J_DRIVER.DV @OSYS$VOLUME"}]),null);
  assert.equal(pickChannel({ channels:[b,a] }),a);
});

test("频谱要核对实际取样时间窗，单凭名称不会重合", () => {
  const c={observable:"FIELD E1 @RF",axis:"GHz",unit:"V/m/GHz",key:"port",mode:"频谱",command:"OBSERVE FIELD E1 rf FFT",window_ns:[1,60],grd_location:"1cm, 0rad, 1cm"};
  assert.equal(matchChannel(c,[{...c,window_ns:[30,60]}]),null);
  assert.equal(matchChannel(c,[{...c,window_ns:null}]),null);
  assert.equal(matchChannel(c,[c]),c);
});
test("同名场探针须核实位置，不能忽略 SUFFIX 后的处理指令", () => {
  const c={observable:"FIELD E1 @PR0",axis:"ns",unit:"V/m",key:"probe0e1",mode:"原始",
    command:"OBSERVE FIELD E1 pr0 SUFFIX probe0e1 DUMP;",grd_location:"5.809cm, 0.000rad, 17.98cm"};
  assert.equal(matchChannel(c,[c]),c);
  assert.equal(matchChannel(c,[{...c,grd_location:"5.942cm, 0.000rad, 17.98cm"}]),null);
  assert.equal(matchChannel(c,[{...c,grd_location:undefined}]),null);
  assert.equal(matchChannel({...c,grd_location:null},[{...c,grd_location:null}]),null);
  assert.equal(matchChannel(c,[{...c,command:c.command.replace("DUMP","TRANSFORM gain DUMP")}]),null);
});

test("叠加图按两组最大绝对值统一显示单位且保留原数组", () => {
  const first = { y:[5e6,null,1] }, second={ y:[-2.5e9] };
  assert.deepEqual(metricScale("W",[first,second]),{unit:"GW",factor:1e9});
  assert.deepEqual(metricScale("V/m/GHz",[first,second]),{unit:"V/m/GHz",factor:1});
  assert.deepEqual(metricScale("A",[first]),{unit:"MA",factor:1e6});
  assert.deepEqual(first.y,[5e6,null,1]);
});

test("外部观测和已隔离的点不能运行，删除原任务后保留来源但禁止重试", () => {
  const r={origin:"generated", status:"failed", source_index:2, source_no:4, task_id:"t"};
  assert.ok(canRetry(r));
  assert.ok(isActive({...r,status:"indexing"}));
  assert.ok(!canRetry({...r,status:"quarantined"}));
  assert.ok(!canRetry({...r,origin:"external"}));
  assert.ok(!canRetry({...r,task_id:null}));
  assert.match(relation({...r,task_id:null}),/已移除.*#4/);
  assert.match(relation({...r,origin:"external"}),/手动关联/);
});

test("独立转译、外部结果和已移除任务的复核互不混淆", async () => {
  const { inLibrary, isTranslation, isTaskScope, bytes, labels } = await import("../src/utils/magicReview.js");
  const record = { origin: "generated", mode: "translation", status: "ready", inputs_current: true };
  assert.equal(isActive(record), false);
  assert.equal(labels.ready, "待确认");
  assert.equal(isTranslation(record), true);
  assert.equal(inLibrary(record, "external"), false);
  assert.equal(inLibrary(record, "translation"), true);
  assert.equal(relation(record), "独立转译");
  assert.equal(canRetry(record), false);
  assert.equal(canRetry({ ...record, status:"failed" }), true);
  const detached = { ...record, mode:"best", source_index:3, status:"failed" };
  assert.equal(inLibrary(detached, "detached"), true);
  assert.equal(inLibrary(detached, "external"), false);
  assert.equal(canRetry(detached), false);
  assert.equal(isTaskScope("translation"), false);
  assert.equal(isTaskScope("sim_1"), true);
  assert.equal(bytes(512), "512 B");
  assert.equal(bytes(1024), "1.0 KiB");
});
