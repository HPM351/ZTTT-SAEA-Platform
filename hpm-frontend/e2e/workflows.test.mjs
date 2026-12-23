// Run via tools/check_project.py. The API below is an actual temporary FastAPI
// server, with only local hardware, file pickers, solver and LLM replaced.
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { chromium } from 'playwright-core';

const { HPM_TEST_ORIGIN: origin, HPM_TEST_ROOT: root, HPM_TEST_REPORT: report } = process.env;
assert.match(origin || '', /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(root && report && existsSync(join(root, 'sample.cst')), 'Use tools/check_project.py');
let browser;
before(async () => {
  const executablePath = [
    process.env.CHROME_PATH,
    ...[process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA]
      .filter(Boolean).flatMap(folder => ['Google/Chrome/Application/chrome.exe',
        'Microsoft/Edge/Application/msedge.exe'].map(file => join(folder, file))),
    '/usr/bin/google-chrome', '/usr/bin/chromium', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ].find(file => file && existsSync(file));
  assert.ok(executablePath, 'Set CHROME_PATH to an installed Chrome, Edge or Chromium executable');
  browser = await chromium.launch({ executablePath, headless: true });
});
after(async () => { await browser?.close(); });

function flow(name, check) {
  test(name, { timeout: 40000 }, async t => {
    const context = await browser.newContext({ viewport: { width: 1600, height: 1000 }, locale: 'zh-CN' });
    t.after(() => context.close());
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    page.on('response', res => {
      if (res.status() >= 400 && res.url().startsWith(origin + '/api/'))
        errors.push(res.status() + ' ' + res.url());
    });
    // Allow local test traffic only. Never send a prompt or file to an external service.
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      return url.origin === origin || ['data:', 'blob:'].includes(url.protocol)
        ? route.continue() : route.abort();
    });
    try {
      await check(page);
      assert.deepEqual(errors, [], 'Unhandled page errors or failed API requests');
    } catch (e) {
      console.error(name, errors, (await page.locator('body').innerText().catch(() => '')).slice(-1400));
      await page.screenshot({ path: join(report, name.split(' ')[0] + '.png'), timeout: 3000 }).catch(() => {});
      throw e;
    }
  });
}

const button = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' });
const text = (page, value) => page.getByText(value, { exact: true });
const visible = locator => locator.waitFor({ state: 'visible' });
async function action(page, path, run, method = 'POST') {
  const [response] = await Promise.all([
    page.waitForResponse(res => new URL(res.url()).pathname === '/api/' + path &&
      res.request().method() === method), run(),
  ]);
  assert.equal(response.status(), 200, path);
  const value = await response.json();
  assert.notEqual(value.status, 'error', JSON.stringify(value).slice(0, 220));
  return value;
}
async function taskPage(page) {
  await page.goto(origin + '/data-center?taskId=sim_browser');
  await visible(page.getByRole('heading', { name: '浏览器样例' }));
  await visible(page.getByRole('row').filter({ hasText: '42.00' }));
}

flow('09 桌面启动立即检查、提示新版且等待用户确认', async page => {
  await page.addInitScript(() => {
    window.shellCalls = [];
    window.__TAURI_INTERNALS__ = {
      invoke: async name => { window.shellCalls.push(name); return true; },
    };
  });
  let checks = 0;
  const installs = [];
  page.on('request', req => {
    if (req.url().includes('/desktop/install_update')) installs.push(req.url());
  });
  let releaseSetup;
  const setupPending = new Promise(resolve => { releaseSetup = resolve; });
  await page.route('**/api/setup/status*', async route => {
    await setupPending;
    await route.fulfill({ json: { status: 'success', needs_cst_setup: true } });
  });
  await page.route('**/api/desktop/check_update', async route => {
    checks++;
    await route.fulfill({ json: {
      status: 'success', current_version: '0.7.5', latest_version: '0.7.6', has_update: true,
      source_label: '测试清单', can_install: true, kind: 'patch', size: 1024, notes: '仅测试更新提醒',
    } });
  });
  try {
    const request = page.waitForRequest('**/api/desktop/check_update');
    await page.goto(origin + '/home');
    assert.equal((await request).postDataJSON().startup, true);
    await visible(text(page, '发现新版本 v0.7.6'));
    await visible(button(page, /下载补丁/));
    assert.ok((await page.evaluate(() => window.shellCalls)).includes('app_ready'));
    releaseSetup();
    await page.waitForTimeout(250);
    const wizard = page.getByRole('dialog').filter({ hasText: '首次启动环境配置' });
    assert.equal(await wizard.isVisible(), false);
    await button(page, '暂不更新').click();
    await visible(wizard);
    await button(page, '暂不更新').waitFor({ state: 'hidden' });
    assert.equal(checks, 1);
    assert.deepEqual(installs, []);
    assert.ok(!(await page.evaluate(() => window.shellCalls)).includes('launch_desktop_update'));
  } finally {
    releaseSetup();
  }
});

flow('01 工作台历史跳转、实际波形和 Excel 文件', async page => {
  await page.goto(origin + '/home');
  const row = page.getByRole('row').filter({ hasText: '浏览器样例' });
  await visible(row);
  assert.match(await row.innerText(), /42/);
  await button(row, '在数据库中查看该实验数据').click();
  await page.waitForURL('**/data-center?taskId=sim_browser');
  await visible(page.getByRole('heading', { name: '浏览器样例' }));
  const [download] = await Promise.all([page.waitForEvent('download'), button(page, '导出 Excel').click()]);
  assert.match(download.suggestedFilename(), /\.xlsx$/i);
  assert.equal(readFileSync(await download.path()).subarray(0, 2).toString(), 'PK');
  const [wave] = await Promise.all([
    page.waitForResponse(r => /\/individuals\/\d+\/waveform$/.test(r.url())),
    button(page, /详情.*波形/).click(),
  ]);
  assert.deepEqual((await wave.json()).waveforms.value_curve.y, [0, 42]);
});

flow('02 设置写入临时目录、刷新后读取、切换主题', async page => {
  await action(page, 'settings', () => page.goto(origin + '/settings'), 'GET');
  const folder = page.locator('.field-block').filter({ hasText: 'AI 助手文档保存位置' }).locator('input');
  const destination = join(root, 'exports');
  await folder.fill(destination);
  const result = await action(page, 'settings', () => button(page, '保存设置').click());
  assert.equal(result.status, 'success');
  await page.reload();
  await visible(folder);
  await page.waitForFunction(path => Array.from(document.querySelectorAll('input')).some(e => e.value === path), destination);
  assert.equal(await folder.inputValue(), destination);
  await button(page, '深色主题').click();
  await visible(page.locator('[aria-label="深色主题"][aria-pressed="true"]'));
});

for (const [kind, path, label, start, api, count] of [
  ['sweep', 'cst-sweep', '03 扫参配置、启动、推送、落库', '启动网格扫参', 'start_sweep', 3],
  ['optimization', 'cst-opt', '04 优化配置、启动、推送、落库', '启动联合优化', 'start_optimization', 8],
]) {
  flow(label, async page => {
    await page.goto(origin + '/' + path);
    const loaded = await action(page, 'load_config', () => button(page, '本地浏览').click());
    assert.equal(loaded.config.configType, kind);
    const input = page.getByPlaceholder(kind === 'sweep' ? '例如: Sweep_Plan_A' : '例如: Run_001');
    await visible(input);
    assert.equal(await input.inputValue(), 'fixture-' + kind);
    const taskName = 'browser-' + kind;
    await input.fill(taskName);
    await button(page, /变量管理/).click();
    if (kind === 'optimization') {
      // The legacy fixture did not save a window. Require an explicit value before saving.
      await button(page, '保存配置').click();
      const startTime = page.getByPlaceholder('必填，按 CST 原时间轴单位填写');
      await visible(startTime);
      assert.equal(await startTime.inputValue(), '');
      await startTime.fill('0.125');
      await startTime.blur();
    }
    await action(page, 'save_config', () => button(page, '保存配置').click());
    await page.keyboard.press('Escape');
    await button(page, '保存配置').waitFor({ state: 'hidden' });
    await page.reload();
    const saved = await action(page, 'load_config', () => button(page, '本地浏览').click());
    assert.equal(saved.config.taskName, taskName);
    assert.equal(saved.config.configType, kind);
    if (kind === 'optimization') assert.equal(saved.config.env.stableTime, 0.125);
    const frames = [];
    page.on('websocket', ws => ws.on('framereceived', ({ payload }) => frames.push(JSON.parse(String(payload)))));
    const task = await action(page, api, () => button(page, start).click());
    assert.ok(task.task_id);
    const deadline = Date.now() + 12000;
    while (!frames.some(f => ['finish', 'error', 'stopped'].includes(f.type)) && Date.now() < deadline)
      await new Promise(resolve => setTimeout(resolve, 50));
    assert.equal(frames.at(-1)?.type, 'finish', JSON.stringify(frames.at(-1)));
    const rows = await action(page, 'tasks/' + task.task_id + '/individuals',
      () => page.goto(origin + '/data-center?taskId=' + task.task_id), 'GET');
    await visible(page.getByRole('heading', { name: taskName }));
    assert.equal(rows.individuals.length, count);
    for (const item of rows.individuals) {
      assert.equal(item.metrics_json.value, item.params_json.x + item.params_json.y);
      assert.ok(item.has_waveform && item.is_valid);
    }
  });
}

flow('05 导入文档、助手流式回复、保存和移除', async page => {
  await taskPage(page);
  await button(page, 'AI 分析').click();
  await text(page, '文档模式').click();
  const files = page.locator('.ai-docs-bar input[type=file]');
  const added = await action(page, 'desktop/chat_docs/upload', () =>
    files.setInputFiles({ name: 'browser.txt', mimeType: 'text/plain', buffer: Buffer.from('browser-marker-314') }));
  assert.equal(added.docs.length, 1);
  await visible(text(page, 'browser.txt'));
  await page.locator('.ai-textarea').fill('请核对本地测试文档');
  await button(page, '发送').click();
  await visible(text(page, '文档核对成功314'));
  const saved = await action(page, 'desktop/chat_docs/save', () => button(page, /存为Markdown/).click());
  assert.ok(resolve(saved.path).startsWith(resolve(root) + (process.platform === 'win32' ? '\\' : '/')));
  assert.match(readFileSync(saved.path, 'utf8'), /文档核对成功314/);
  const removed = await action(page, 'desktop/chat_docs/remove', () => button(page, '移除这份文档').click());
  assert.deepEqual(removed.docs, []);
});

flow('06 加载合成神经网络并核对正向预测', async page => {
  await page.goto(origin + '/nn');
  await page.locator('.n-base-selection').filter({ hasText: '请选择预训练的神经网络模型' }).click();
  await page.getByText(/Browser Model · Finetuned_/).first().click();
  const model = await action(page, 'nn/load', () => button(page, /加载.*切换模型/).click());
  assert.equal(model.input_dim, 2);
  await page.getByText(/正向预测 \(Prediction\)/).click();
  const output = await action(page, 'nn/predict', () => button(page, '执行预测').click());
  assert.ok(Math.abs(output.raw_predictions[0] - 0.3) < 1e-6);
  assert.deepEqual(output.local_shap, [33.33, 66.67]);
  // The Efficiency output is displayed as a percentage in the Vue dashboard.
  await visible(page.locator('.prediction-tile').filter({ hasText: /Output\s*30\.00/ }));
});

flow('07 数据库波形按元数据切换时间与频率坐标轴', async page => {
  // Observe the labels ECharts draws on this chart, including labels on newly created canvases.
  await page.addInitScript(() => {
    window.lastWaveAxis = null;
    const draw = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function(label, ...args) {
      if (this.canvas.closest('.waveform-chart-box') && ['时间 (CST 原单位)', '频率 (CST 原单位)', '频率 (GHz)'].includes(label))
        window.lastWaveAxis = label;
      return draw.call(this, label, ...args);
    };
  });
  await taskPage(page);
  await button(page, /详情.*波形/).click();
  const drawn = label => page.waitForFunction(expected => window.lastWaveAxis === expected, label);
  await drawn('时间 (CST 原单位)');
  for (const [key, axis] of [['频率 (GHz)_curve', '频率 (CST 原单位)'], ['mainmode', '频率 (GHz)']]) {
    await text(page, key).first().click();
    await drawn(axis);
    await text(page, 'value_curve').first().click();
    await drawn('时间 (CST 原单位)');
  }
});

flow('08 选装组件：第一次启动的下载页、暂不安装、设置页里下载安装', async page => {
  // What the installer's optional-components page would have left behind is a file next to the data directory.
  const selection = join(root, 'sandbox', 'addon_selection.json');
  writeFileSync(selection, JSON.stringify({ pytorch: true }));
  try {
    await page.goto(origin + '/home');
    const firstLaunch = () => page.getByRole('dialog').filter({ hasText: '现在下载安装时勾选的组件吗' });
    await visible(firstLaunch());
    await visible(firstLaunch().getByText('PyTorch 运行库', { exact: true }));
    assert.equal(await firstLaunch().getByText('本地知识库运行库和向量模型', { exact: true }).count(), 0,
      '只有安装时勾过的组件出现');
    await action(page, 'setup/addons/dismiss', () => button(page, '暂不安装，以后在设置里装').click());
    await firstLaunch().waitFor({ state: 'hidden' });
    await action(page, 'setup/addons', () => page.goto(origin + '/home'), 'GET');
    await visible(page.getByRole('row').filter({ hasText: '浏览器样例' }));
    assert.equal(await firstLaunch().count(), 0, '说过暂不安装，下次启动不再弹');

    await page.goto(origin + '/settings');
    const knowledgeBase = page.locator('.addon-row').filter({ hasText: '本地 Embedding 知识库' });
    const status = await action(page, 'setup/addons', () => button(knowledgeBase, '下载安装').click(), 'GET');
    assert.deepEqual(status.pending, []);
    const wizard = () => page.getByRole('dialog').filter({ hasText: '下载可选功能组件' });
    await visible(wizard());
    assert.equal(await wizard().locator('.addon-option').count(), 2, '知识库把 PyTorch 一起带上');
    const ticked = () => wizard().locator('.addon-option.is-selected').count();
    // Clearing PyTorch clears the knowledge base; ticking the knowledge base ticks PyTorch again.
    await wizard().locator('.addon-option .n-checkbox').nth(0).evaluate(element => element.click());
    assert.equal(await ticked(), 0);
    await wizard().locator('.addon-option .n-checkbox').nth(1).evaluate(element => element.click());
    assert.equal(await ticked(), 2);
    const started = await action(page, 'setup/addons/install', () => button(page, '开始下载').click());
    assert.deepEqual(started.job.requested, ['pytorch', 'embedding']);
    await visible(wizard().getByText(/装好了，已经生效/));
    await visible(wizard().getByText(/知识库内容（kb_data）还没放进去/));
    await button(page, '完成').click();
    await wizard().waitFor({ state: 'hidden' });
    await knowledgeBase.getByRole('button', { name: '下载安装', exact: true }).waitFor({ state: 'hidden' });
  } finally {
    writeFileSync(selection, JSON.stringify({}));
  }
});
