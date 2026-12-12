const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");

// The AI panel's two working modes (12-12; the library-wide mode was merged into the read-only one that evening):
// one or several tasks picked in the panel, or documents.
// Run the panel's own declarations with the state they read given as bindings (the same idea as task-views.test.cjs).
function loadPanel(names, bindings) {
  const filename = path.join(__dirname, "../src/components/AIPanel.vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const script = compileScript(descriptor, { id: "AIPanel" });
  const declarations = script.scriptSetupAst.flatMap(node => node.type === "FunctionDeclaration" ? [node] : node.declarations || []);
  const context = vm.createContext({ ref, ...bindings, AbortController, FormData, localStorage: { getItem: () => null, setItem() {} } });
  for (const name of names) {
    const declaration = declarations.find(item => item.id && item.id.name === name);
    assert.ok(declaration, "Missing declaration " + name);
    const { start, end } = declaration.init || declaration;
    context[name] = vm.runInContext("(" + descriptor.scriptSetup.content.slice(start, end) + ")", context);
  }
  return context;
}

const ref = value => ({ value });
const computedLike = getter => ({ get value() { return getter(); } });
// objects built inside the vm context have another prototype: compare their plain copy
const snapshot = value => JSON.parse(JSON.stringify(value));
const CONSTANTS = ["DOCS_CONVERSATION", "MAX_SELECTED_TASKS", "TASK_STATUS_LABELS", "QUICK_PROMPTS", "MODE_OPTIONS", "followPageTask"];
const read = (...parts) => fs.readFileSync(path.join(__dirname, ...parts), "utf8");
const SIX = ["a", "b", "c", "d", "e", "f"];

test("the panel follows the page's task until the user picks; one or several tasks can be picked", () => {
  const props = { taskId: "sim_page" };
  const mode = ref("task"), pickedTaskIds = ref(null), taskRows = ref([]);
  const warnings = [];
  const page = loadPanel([...CONSTANTS, "defaultTaskIds", "selectedTaskIds", "selectedCount", "conversationKeyFor", "conversationKey",
    "canChat", "onTasksPicked", "chatRequestBody"],
    { props, mode, pickedTaskIds, taskRows, computed: computedLike, toast: { warning: (text) => warnings.push(text) } });
  // nothing picked yet: the page's task (the one that is running) is read, and the conversation is that task's own
  assert.deepEqual(snapshot([page.selectedTaskIds.value, page.conversationKey.value, page.canChat.value]), [["sim_page"], "sim_page", true]);
  assert.deepEqual(snapshot(page.chatRequestBody("进展", "auto", {})),
    { task_id: "sim_page", task_ids: ["sim_page"], message: "进展", thinking_effort: "auto", mode: "task" });
  // the user picks two: followed from then on; the conversation is kept under a key that does not depend on the order picked
  page.onTasksPicked(["sim_b", "sim_a"]);
  assert.deepEqual(snapshot(page.chatRequestBody("比较", "high", {})),
    { task_id: "multi.sim_a.sim_b", task_ids: ["sim_b", "sim_a"], message: "比较", thinking_effort: "high", mode: "task" });
  page.onTasksPicked(["sim_a", "sim_b", "sim_a"]);
  assert.deepEqual(snapshot(page.selectedTaskIds.value), ["sim_a", "sim_b"]);
  // more than the limit: that pick is not taken, the six-or-fewer already picked stay
  page.onTasksPicked([...SIX, "g"]);
  assert.deepEqual(snapshot(page.selectedTaskIds.value), ["sim_a", "sim_b"]);
  assert.deepEqual(warnings, ["一次最多对着 6 个任务"]);
  page.onTasksPicked(SIX);
  // documents mode reads the same tasks next to the documents and keeps one standing conversation
  mode.value = "docs";
  assert.deepEqual(snapshot(page.chatRequestBody("总结", "auto", { provider_id: "p", model: "m" })),
    { task_id: "__docs__", task_ids: SIX, message: "总结", thinking_effort: "auto", mode: "docs", provider_id: "p", model: "m" });
  // nothing picked anywhere: nothing to read, though documents can still be discussed
  page.onTasksPicked([]);
  mode.value = "task";
  assert.deepEqual(snapshot([page.selectedTaskIds.value, page.conversationKey.value, page.canChat.value]), [[], "", false]);
  mode.value = "docs";
  assert.equal(page.canChat.value, true);
  // when the page shows another task the panel follows it again
  const panel = read("..", "src", "components", "AIPanel.vue");
  assert.match(panel, /watch\(\(\) => props\.taskId, \(\) => \{\s*pickedTaskIds\.value = null;/);
});

test("a workspace switch cancels the stream, detaches the page task and ignores late task, document and history responses", async () => {
  const pending = [], events = [];
  const delayed = (url, { signal }) => new Promise(resolve => pending.push({ url, signal, resolve }));
  const page = loadPanel([...CONSTANTS, "mode", "pickedTaskIds", "taskRows", "taskListLoaded", "taskListLoading",
    "defaultTaskIds", "selectedTaskIds", "taskSelectOptions", "conversationKeyFor", "conversationKey", "displayContext",
    "messages", "inputText", "loading", "clearingTasks", "docs", "uploading", "savingDoc", "fileInput", "workspaceRequests",
    "taskRequest", "revision", "stopStreaming", "onWorkspaceChanged", "loadHistory", "loadTasks", "loadDocs", "uploadDocs"], {
    props: { taskId: "same", contextLabel: "old name" }, computed: computedLike,
    emit: key => events.push(key), fetch: delayed, axios: { post: (url, _, options) => delayed(url, options) },
    installAuthInterceptor() {}, normalizeStoredMessage: value => value, scrollToBottom() {},
    toast: { error: assert.fail, success: assert.fail },
  });
  const stream = page.activeAbortController = new AbortController();
  page.loading.value = true;
  page.pickedTaskIds.value = ["same", "other"];
  page.mode.value = "docs";
  page.taskRows.value = [{ id: "same", name: "old" }];
  page.messages.value = [{ content: "old", streaming: true }];
  page.docs.value = ["old"];
  page.inputText.value = "draft";
  page.clearingTasks.value.add("__docs__");
  page.savingDoc.value = "md";
  page.fileInput.value = { value: "old.txt" };
  const oldRequests = [page.loadTasks(), page.loadHistory(), page.loadDocs(), page.uploadDocs(["old"])];
  assert.equal(pending.length, 4);
  page.onWorkspaceChanged();
  assert.ok(stream.signal.aborted && pending.every(item => item.signal.aborted));
  assert.deepEqual(events, ["close"]);
  assert.deepEqual(snapshot([page.selectedTaskIds.value, page.taskSelectOptions.value, page.messages.value, page.docs.value]), [[], [], [], []]);
  assert.deepEqual([page.mode.value, page.fileInput.value.value, page.inputText.value, page.loading.value, page.clearingTasks.value.size,
    page.uploading.value, page.savingDoc.value, page.taskListLoading.value], ["task", "", "", false, 0, false, "", false]);
  page.taskRows.value = [{ id: "same", name: "new" }];
  page.pickedTaskIds.value = ["same"];
  page.uploading.value = true;
  const data = { status: "success", tasks: [{ id: "same", name: "old" }], messages: ["old"], docs: ["old"] };
  for (const item of pending) item.resolve({ ok: true, json: async () => data, data });
  await Promise.all(oldRequests);
  assert.equal(page.displayContext.value, "new · same");
  assert.deepEqual(snapshot([page.messages.value, page.docs.value, page.uploading.value]), [[], [], true]);
  for (const file of ["components/AIPanel.vue", "views/Home.vue", "views/DataCenter.vue"]) {
    const source = read("..", "src", file);
    for (const verb of ["add", "remove"]) assert.ok(source.includes(`${verb}EventListener("hpm-workspace-changed", onWorkspaceChanged)`), file);
  }
  assert.ok(read("..", "src", "views", "Settings.vue").includes('dispatchEvent(new CustomEvent("hpm-workspace-changed"))'));
});

test("the panel and the backend build the conversation key and the task limit the same way", () => {
  const page = loadPanel(["conversationKeyFor", "DOCS_CONVERSATION", "MAX_SELECTED_TASKS"], {});
  const backend = read("..", "..", "engine", "task_chat.py");
  assert.ok(backend.includes(`DOCS_CONVERSATION = "${page.DOCS_CONVERSATION}"`));
  assert.ok(backend.includes('MULTI_PREFIX = "multi."') && backend.includes('MULTI_PREFIX + ".".join(ids)'));
  assert.ok(backend.includes("return ids[0] if len(ids) == 1"));
  // the examples the backend test pins (test_chat_modes) give the same keys here
  assert.equal(page.conversationKeyFor(["sim_b", "sim_a"]), "multi.sim_a.sim_b");
  assert.equal(page.conversationKeyFor(["sim_a"]), "sim_a");
  assert.equal(page.conversationKeyFor([" sim_a ", "", "sim_a"]), "sim_a");
  assert.equal(page.conversationKeyFor([]), "");
  assert.ok(read("..", "..", "engine", "chat_context.py").includes(`MAX_TASKS = ${page.MAX_SELECTED_TASKS}`));
});

test("each mode offers its own opening questions and names what it read", () => {
  const props = { taskId: "", contextLabel: "" };
  const mode = ref("task"), pickedTaskIds = ref(null), taskRows = ref([]);
  const page = loadPanel([...CONSTANTS, "defaultTaskIds", "selectedTaskIds", "selectedCount", "quickPrompts", "factsLabel", "emptyTitle", "emptyDesc"],
    { props, mode, pickedTaskIds, taskRows, computed: computedLike });
  assert.equal(page.quickPrompts.value, page.QUICK_PROMPTS.task);
  assert.equal(page.factsLabel.value, "已查阅任务快照");
  assert.equal(page.emptyTitle.value, "尚未选定任务");
  assert.match(page.emptyDesc.value, /下拉框/);
  // several tasks: comparing them is what the opening questions are about
  pickedTaskIds.value = ["sim_a", "sim_b"];
  assert.equal(page.emptyTitle.value, "对比选中的 2 个任务");
  assert.equal(page.quickPrompts.value, page.QUICK_PROMPTS.compare);
  assert.match(page.emptyDesc.value, /口径/);
  mode.value = "docs";
  assert.equal(page.quickPrompts.value, page.QUICK_PROMPTS.docs);
  assert.equal(page.factsLabel.value, "已查阅资料");
  assert.match(page.emptyDesc.value, /Word 或 Markdown/);
  assert.deepEqual(snapshot(page.MODE_OPTIONS.map(option => option.value)), ["task", "docs"]);
  for (const prompt of [...page.QUICK_PROMPTS.compare, ...page.QUICK_PROMPTS.docs]) assert.ok(prompt.length > 5);
});

test("the picker shows a task's name, size, state and date, finds it by name, id or tube, and lists the page's task even without points", () => {
  const props = { taskId: "sim_running", contextLabel: "Run 002" };
  const row = { id: "sim_1c0d", name: "混合 BO 14 号", status: "completed", points: 48, created_at: "2026-12-12 03:33:22", tube: "ACO FR" };
  const twin = { id: "sim_twin", name: "混合 BO 14 号", status: "stopped", points: 3, created_at: "2026-12-13 09:00:00", tube: "ACO FR" };
  const page = loadPanel([...CONSTANTS, "taskOptionLabel", "taskTagLabel", "taskSearchText", "taskFilter", "taskSelectOptions", "defaultTaskIds", "taskPlaceholder"],
    { props, taskRows: ref([row, twin]), mode: ref("task"), taskListLoaded: ref(true), computed: computedLike });
  assert.equal(page.taskOptionLabel(row), "混合 BO 14 号 · 48 点 · 已完成 · 12-12 03:33");
  assert.equal(page.taskOptionLabel({ id: "sim_x", status: "stopped" }), "sim_x · 已停止");
  // the tag drawn in the box carries the name only, so that several picked tasks fit; two tasks with one name get the date too
  assert.equal(page.taskTagLabel({ id: "sim_x" }), "sim_x");
  assert.equal(page.taskTagLabel({ id: "sim_y", name: "普通 BO" }), "普通 BO");
  assert.equal(page.taskTagLabel(row, [row]), "混合 BO 14 号");
  assert.equal(page.taskTagLabel(twin, [row, twin]), "混合 BO 14 号 · 12-13 09:00");
  const option = { value: row.id, label: page.taskOptionLabel(row), search: page.taskSearchText(row) };
  for (const pattern of ["14 号", "sim_1c0d", "aco fr", "  ACO "]) {
    assert.equal(page.taskFilter(pattern, option), true, pattern);
  }
  assert.equal(page.taskFilter("没有的", option), false);
  // a task that has just started has no points yet, so it is not in the list; it still has to be pickable because the panel opens on it
  const first = page.taskSelectOptions.value[0];
  assert.deepEqual(snapshot([first.value, first.label, first.tag, page.taskSelectOptions.value.length]), ["sim_running", "sim_running · Run 002", "Run 002", 3]);
  assert.equal(page.taskSelectOptions.value[1].tag, "混合 BO 14 号 · 12-12 03:33");
  assert.equal(page.taskPlaceholder.value, "选择要对话的任务，可以多选");
});

test("a saved document is named after the first heading of the reply, or by date and time", () => {
  const page = loadPanel(["documentStem"], {});
  assert.equal(page.documentStem("开头一句\n\n## 第一步：对比\n正文"), "第一步：对比");
  assert.equal(page.documentStem("# " + "很长的标题".repeat(30)).length, 60);
  assert.equal(page.documentStem("没有标题的回复", new Date(2026, 11, 12, 9, 5)), "AI助手文档_20261212_0905");
});

test("Escape only closes an open dropdown; the panel goes when no dropdown is open (12-12, found on a real page)", () => {
  const props = { visible: true };
  const emitted = [];
  let menus = [{ height: 200 }];
  const page = loadPanel(["escapeBelongsToDropdown", "onGlobalKeydown"],
    { props, isFocusMode: ref(false), document: { querySelectorAll: () => menus.map((menu) => ({ getBoundingClientRect: () => menu })) },
      emit: (...args) => emitted.push(args) });
  const escape = (selectOpen) => ({ key: "Escape", target: { closest: () => (selectOpen ? {} : null) } });
  page.onGlobalKeydown(escape(true));
  assert.deepEqual(emitted, [], "the dropdown's menu is drawn and the dropdown counts itself open: the menu closes, the panel stays");
  page.onGlobalKeydown(escape(false));
  assert.deepEqual(emitted, [["close"]], "a menu is drawn but the key came from somewhere else: the panel goes as before");
  menus = [{ height: 0 }];
  page.onGlobalKeydown(escape(true));
  assert.deepEqual(emitted, [["close"], ["close"]], "no menu drawn (a searchable dropdown still counts itself active while its input has focus): the panel goes");
  menus = [{ height: 200 }];
  page.onGlobalKeydown(escape(false));
  assert.deepEqual(emitted, [["close"], ["close"], ["close"]], "the menu is still fading out but the dropdown no longer counts itself open: the panel goes");
  // the page's own dropdown (history tasks) was opened earlier: its closed menu sits first in the page, the panel's is drawn
  menus = [{ height: 0 }, { height: 200 }];
  page.onGlobalKeydown(escape(true));
  assert.deepEqual(emitted, [["close"], ["close"], ["close"]], "the first menu in the page is closed but another is drawn: the menu closes, the panel stays");
  // the listener has to see the key before the dropdown removes its own "open" mark, so it sits in the capture phase
  const panel = read("..", "src", "components", "AIPanel.vue");
  assert.ok(panel.includes('addEventListener("keydown", onGlobalKeydown, true)'));
  assert.ok(panel.includes('removeEventListener("keydown", onGlobalKeydown, true)'));
});

test("the panel offers the modes, one picker for several tasks, uploads and save buttons, and the save location lives on the settings page", () => {
  const panel = read("..", "src", "components", "AIPanel.vue");
  const template = panel.slice(panel.indexOf("<template>"), panel.indexOf("<script setup>"));
  for (const needed of ["v-model=\"mode\"", 'aria-label="助手的工作模式"', 'aria-label="选择要对话的任务，可以多选"', ':value="selectedTaskIds"',
    '@update:value="onTasksPicked"', ':render-tag="renderTaskTag"', 'type="file"', "@change=\"onFilesPicked\"", "saveAsDocument(msg, format.value)",
    "{{ factsLabel }}", "{{ docChars(doc) }}", "{{ emptyDesc }}"]) {
    assert.ok(template.includes(needed), "the panel lost " + needed);
  }
  // 12-12, the user found the boxes too flat and the picked tasks folded into "+3": one size up, and no folding
  assert.ok(!panel.includes("max-tag-count"), "picked tasks are folded into a count again");
  assert.match(template, /size="small"\s+class="ai-task-select"/);
  assert.match(template, /class="ai-model-select"\s+size="small"/);
  assert.match(template, /class="ai-effort-select"\s+size="small"/);
  // the tag keeps the dropdown's own close button (keyboard and backspace behave as before) and shows the short name
  assert.ok(panel.includes("h(NTag, {") && panel.includes("internalCloseIsButtonTag: false,") && panel.includes("option.tag || option.label"));
  for (const stale of ['v-if="taskId"', ":disabled=\"!taskId", "taskId ?", "全局分析"]) {
    assert.ok(!template.includes(stale), "the panel still shows: " + stale);
  }
  for (const stale of ['value: "global"', "chooseFolder", "docFolder"]) {
    assert.ok(!panel.includes(stale), "the panel still has: " + stale);
  }
  // the writes that leave the machine's memory (upload, save) go through axios, which attaches the session token;
  // where to save is not sent: the backend takes it from the settings
  assert.ok(panel.includes('axios.post("/api/desktop/chat_docs/upload"') && panel.includes('axios.post("/api/desktop/chat_docs/save", {'));
  assert.ok(!panel.includes("folder:"));
  assert.ok(panel.includes('axios.post("/api/settings", { assistant_docs_dir: folder })'));   // the folder picked in the panel before is carried over once
  const settings = read("..", "src", "views", "Settings.vue");
  for (const needed of ['v-model:value="form.assistant_docs_dir"', "pickDir('assistant_docs_dir'", "assistant_docs_dir: form.assistant_docs_dir.trim()",
    "form.assistant_docs_dir = s.assistant_docs_dir", "assistant_docs_dir: \"\","]) {
    assert.ok(settings.includes(needed), "the settings page lost " + needed);
  }
  for (const view of ["CstOpt", "DataCenter"]) {
    const source = read("..", "src", "views", view + ".vue");
    assert.ok(/<AIPanel[\s\S]*?:task-id=/.test(source), view + " no longer hands its task to the panel");
  }
});
