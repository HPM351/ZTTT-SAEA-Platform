// Run via tools/check_project.py. The API below is an actual temporary FastAPI
// server, with only local hardware, file pickers, solver and LLM replaced.
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { chromium } from 'playwright-core';
import { createHash } from 'node:crypto';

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

flow('12 Agent 接入默认只读，撤销历史查询时一并撤销导入', async page => {
  await action(page, 'settings', () => page.goto(origin + '/settings'), 'GET');
  await button(page.locator('.settings-nav'), '外部 Agent 接入').click();
  const card = page.locator('#sec-bo-agent');
  const history = card.getByRole('checkbox', { name: '允许只读查询同工程的历史记录' });
  const write = card.getByRole('checkbox', { name: '允许经逐次确认后导入 CST 数据集' });
  assert.equal(await history.isChecked(), true);
  assert.equal(await write.isChecked(), false);
  await write.click();
  await visible(card.getByText(/请逐次在本机弹窗中核对工程/));
  await history.click();
  assert.equal(await write.isChecked(), false);
  assert.equal(await write.isDisabled(), true);
  await history.click();
  assert.equal(await write.isChecked(), false);
  assert.equal(await write.isEnabled(), true);
});

flow('11 设置导航跟随内部滚动、点击与卡片高度变化', async page => {
  await action(page, 'settings', () => page.goto(origin + '/settings'), 'GET');
  const scroller = page.locator('.settings-page');
  const nav = page.locator('.settings-nav');
  const current = id => visible(nav.locator(`.is-active[aria-current="location"][aria-controls="${id}"]`));
  await current('sec-sim');
  await page.mouse.move(940, 400);
  await page.mouse.wheel(0, await page.locator('#sec-sim').evaluate(el => el.offsetHeight + 160));
  await current('sec-magic');
  await button(nav, '数据与存储').click();
  await current('sec-storage');
  assert.equal(await page.evaluate(() => window.scrollY), 0);
  await button(nav, '前端 AI 助手').click();
  await page.waitForFunction(() => Math.abs(document.querySelector('#sec-chat-llm').getBoundingClientRect().top
    - document.querySelector('.settings-page').getBoundingClientRect().top) <= 1);
  await current('sec-chat-llm');

  // Simulate a section expanding after loading, without relying on a scroll event.
  await scroller.evaluate(el => {
    el.style.overflowAnchor = 'none';
    el.querySelector('#sec-llm').style.paddingBottom = '400px';
  });
  await current('sec-llm');
  await scroller.evaluate(el => { el.querySelector('#sec-llm').style.paddingBottom = ''; });
  await current('sec-chat-llm');

  await scroller.evaluate(el => { el.scrollTop = el.scrollHeight; });
  await current('sec-desktop');
  await button(nav, '可选功能组件').click();
  await current('sec-addons');
  await button(nav, '界面外观').click();
  await current('sec-desktop');
  await scroller.evaluate(el => { el.scrollTop = 0; });
  await current('sec-sim');
  assert.equal(await nav.locator('.is-active').count(), 1);

  // Desktop has a different list of cards and a taller final section.
  await page.addInitScript(() => { window.__TAURI_INTERNALS__ = { invoke: async () => true }; });
  await page.route('**/api/desktop/check_update', route =>
    route.fulfill({ json: { status: 'success', has_update: false } }));
  const commands = [
    ['progress', '进度', '算到哪了', '当前任务、已完成量和运行阶段'],
    ['best', '最优结果'], ['params', '最优参数'], ['trend', '收敛趋势'], ['time', '运行时间'],
    ['recent', '最近任务'], ['last', '上次任务'], ['system', '电脑状态'], ['help', '帮助'],
  ].map(([id, label, example = label, description = label]) => ({ id, label, example, description }));
  await page.route('**/api/wechat/status', route =>
    route.fulfill({ json: { state: 'idle', bound: false, saved: false, can_save: true, commands } }));
  const reply = ['混合 BO 测试任务', '已完成 4 / 10', '状态 运行中', '当前阶段 优化',
    '已用时间 8 分钟', '最近记录 4', '可行点 2', '任务预览结束'].join('\n');
  let previewReady;
  await page.route('**/api/wechat/preview?*', async route => {
    await previewReady;
    await route.fulfill({ json: { text: reply } });
  });
  const aligned = id => page.waitForFunction(sectionId => {
    const el = document.querySelector('.settings-page');
    const offset = document.getElementById(sectionId).getBoundingClientRect().top - el.getBoundingClientRect().top;
    return Math.abs(Math.min(offset, el.scrollHeight - el.clientHeight - el.scrollTop)) <= 1;
  }, id);
  for (const manual of [false, true]) {
    let release;
    previewReady = new Promise(resolve => { release = resolve; });
    await action(page, 'settings', () => page.reload(), 'GET');
    await scroller.evaluate(el => { el.scrollTop = 0; });
    await current('sec-sim');
    await button(nav, '外观与桌面更新').click();
    const wechat = page.locator('#sec-wechat');
    try {
      await visible(wechat.locator('.reply[aria-busy=true]'));
      await aligned('sec-desktop');
      await current('sec-desktop');
      if (manual) {
        await page.mouse.move(940, 400);
        await page.mouse.wheel(0, await scroller.evaluate(el => Math.round(
          el.querySelector('#sec-wechat').getBoundingClientRect().top - el.getBoundingClientRect().top - 16)));
        await current('sec-wechat');
      }
      const before = await wechat.evaluate(el => ({ height: el.offsetHeight, y: el.closest('.settings-page').scrollTop }));
      release();
      await visible(wechat.locator('.reply').filter({ hasText: '任务预览结束' }));
      assert.ok(await wechat.evaluate(el => el.offsetHeight) > before.height, '预览必须实际撑高卡片');
      if (!manual) {
        await aligned('sec-desktop');
        await current('sec-desktop');
      } else {
        // Allow the layout observer and its queued update to run before checking cancellation.
        await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
        assert.ok(Math.abs(await scroller.evaluate(el => el.scrollTop) - before.y) <= 1);
        await current('sec-wechat');
      }
    } finally {
      release();
    }
  }
  await button(nav, '微信只读助手').click();
  await aligned('sec-wechat');
  await current('sec-wechat');
  await page.mouse.move(940, 400);
  await page.mouse.wheel(0, -await scroller.evaluate(el => el.scrollHeight));
  await current('sec-sim');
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

flow('10 混合 BO 三模式、只读核验、导入撤销与预算往返', async page => {
  const cstPath = join(root, 'sample.cst');
  const projectRevision = createHash('sha256').update(readFileSync(cstPath)).digest('hex');
  const draft = { cstPath, projectRevision, taskName: 'browser-bo', env: { stableTime: 0, useStableTime: true, solverTimeout: 7200 },
    paramsList: [{ id:'x', name:'x', val:1, min:1, max:3, opt:true }],
    targetsList: [{ id:'v', name:'value', path:'result', mode:'maximize', multiplier:1,
      reference_scale:1, weight:1, extractMethod:'time_mean' }],
    algo: { type:'BO-COLD', nGen:1, nPop:10, bo:{ roleMode:'project', objective:'value',
      hybridRandom:1, jointPerturbation:false, maxCalls:3, confirmationCount:0,
      physics:{workingRatio:false}, band:{enabled:false,rescue:false}, lock:{enabled:false}, reuse:{enabled:false} } } };
  const writes = [];
  page.on('request', req => {
    if (/\/(start_optimization|save_config|precheck)$/.test(req.url())) writes.push(req.url());
  });
  // 合成工程没有 CST SDK 或结果目录。路径下拉框用空树，核验仍由真实后端返回待确认。
  await page.route('**/api/cst_datasets/paths', route => route.fulfill({json:{status:'success',paths:[]}}));
  await page.goto(origin + '/cst-opt?bo=online&editor=bo');
  const simple = page.getByTestId('bo-simple-setup');
  await visible(simple);
  const arrangement = simple.locator('section').last();
  const llm = arrangement.locator('.n-switch[aria-label="LLM 助手"]');
  const reuse = arrangement.locator('.n-switch[aria-label="复用同一工程的历史设计"]');
  const cap = simple.getByLabel('总仿真次数上限',{exact:true});
  const magic = arrangement.locator('.n-switch[aria-label="最优点 MAGIC 复核"]');
  assert.equal(await arrangement.locator('.n-switch').count(), 2);
  assert.equal(await magic.count(), 0);
  await visible(text(arrangement, '利用已有数据提升仿真效率。'));
  assert.equal(await llm.getAttribute('aria-checked'), 'true');
  assert.equal(await reuse.getAttribute('aria-checked'), 'true');
  // 没有可配对的变量时，开局为基准点 + 12 个铺开点，计划次数不直接写成上限。
  const summary = page.locator('.bo-summary');
  // 文字操作不套用实体按钮的立体背景、阴影和伪元素描边。
  for (const link of [button(simple,'自定义目标及约束 →'), button(summary,'前往完全模式核对 →'),
    button(simple,'按当前计划锁定 43 次'),button(simple,'自行配置选点策略 · 转到完全模式')]) {
    await visible(link);
    assert.deepEqual(await link.evaluate(el => {
      const css=getComputedStyle(el);
      return [css.backgroundImage, css.boxShadow, getComputedStyle(el,'::after').content];
    }), ['none','none','none']);
  }
  assert.notEqual(await button(simple,'提高功率').evaluate(el=>getComputedStyle(el).boxShadow),'none');
  for (const phase of ['开局 13','搜索 30','历史复验 0','预计最多 43 次']) await visible(text(summary,phase));
  assert.equal(await cap.inputValue(), '');
  assert.doesNotMatch(await summary.innerText(), /MAGIC 复核/);
  await button(simple,'按当前计划锁定 43 次').click();
  assert.equal(await cap.inputValue(), '43');
  await visible(text(summary, '总仿真次数上限 43 次'));
  assert.equal(await simple.getByLabel('起振时间（统计起点）', {exact:true}).getAttribute('placeholder'), '填写正整数');
  const band = simple.locator('.band .n-switch');
  const limit = simple.locator('.limits .n-switch');
  assert.equal(await band.getAttribute('aria-checked'),'true');
  await button(page,'提高效率').click();
  assert.equal(await simple.locator('.editor .n-auto-complete input').inputValue(),'Tables\\1D Results\\EFF');
  assert.equal(await limit.getAttribute('aria-checked'),'true');
  assert.equal(await simple.getByLabel('波动上限',{exact:true}).inputValue(),'5');
  await button(simple,'取消').click();
  await button(page, '导入 JSON').click();
  await page.locator('.draft textarea').fill(JSON.stringify({status:'ready_for_review',config:draft}));
  const checked = await action(page,'bo/preview',()=>button(page,'核验并比较').click());
  assert.equal(checked.status, 'review', JSON.stringify(checked.errors));
  assert.equal(checked.budget.upper_bound, 3);
  await page.locator('.draft .n-checkbox').click();
  await button(page,'填入页面').click();
  assert.equal(await cap.inputValue(), '3');
  assert.equal(await magic.count(),0);
  assert.equal(await llm.getAttribute('aria-checked'), 'false');
  assert.equal(await reuse.getAttribute('aria-checked'), 'false');
  assert.equal(await band.getAttribute('aria-checked'),'false');
  assert.equal(await limit.getAttribute('aria-checked'),'false');
  await limit.click();
  await simple.getByLabel('波动上限',{exact:true}).fill('10');
  await simple.getByLabel('波动上限',{exact:true}).press('Tab');
  await band.click();
  await simple.getByLabel('中心频率',{exact:true}).fill('3');
  await simple.getByLabel('允许偏差',{exact:true}).fill('0.1');
  await simple.getByLabel('允许偏差',{exact:true}).press('Tab');
  await band.click();
  await band.click();
  assert.equal(await simple.getByLabel('允许偏差',{exact:true}).inputValue(),'0.1');
  await band.click();
  await cap.fill('8');
  await cap.press('Tab');
  await visible(text(summary,'搜索 6'));
  await llm.click();
  assert.equal(await llm.getAttribute('aria-checked'), 'true');
  for (const name of ['标准模式','完全模式','简易模式']) {
    await page.getByRole('radio',{name,exact:true}).click();
    if (name !== '简易模式') {
      if (name === '标准模式') await visible(text(page, '开跑前体检').first());
      await page.locator('.config-workspace-drawer').getByText('目标与环境',{exact:true}).click();
      const env = page.locator('.config-workspace-drawer .env-panel');
      await visible(env);
      assert.doesNotMatch(await env.innerText(),/单次求解超时/);
      assert.match(await env.innerText(),/求解状态轮询间隔/);
    }
  }
  assert.equal(await llm.getAttribute('aria-checked'), 'true');
  assert.equal(await cap.inputValue(), '8');
  async function exportedDraft() {
    const [download] = await Promise.all([page.waitForEvent('download'), button(page,'导出 JSON').click()]);
    return JSON.parse(readFileSync(await download.path(),'utf8'));
  }
  const out = await exportedDraft();
  assert.equal(out.projectRevision,projectRevision);
  assert.equal(out.algo.bo.maxCalls,8);
  assert.equal(out.algo.bo.confirmationMode, 'off');
  assert.equal(out.algo.bo.confirmationCount, 0);
  assert.equal(out.algo.nGen,6);
  assert.equal(out.env.stableTime,0);
  assert.equal(out.env.solverTimeout,7200);
  assert.equal(out.algo.bo.llmAssist.enabled,true);
  assert.equal(out.algo.bo.llmAssist.precheck,true);
  assert.equal(out.algo.bo.llmAssist.report,true);
  assert.equal(out.algo.bo.llmAssist.warmStart.count,1);
  assert.equal(out.algo.bo.llmAssist.warmStart.afterSpread,undefined);
  assert.equal(out.algo.bo.physics.quota,undefined);
  assert.equal(out.algo.bo.reuse.enabled,false);
  assert.equal(out.algo.bo.parameterDecimals,null);
  assert.equal(out.targetsList[0].name,'value');
  assert.equal(out.targetsList.length,1);
  assert.equal(out.targetsList[0].constraints.enable,true);
  assert.equal(out.targetsList[0].constraints.max_fluc,10);
  assert.equal(out.targetsList[0].constraints.fluc_type,'relative');
  // 普通 value 不配对。切换功率与效率时始终只有一个主目标和一个公用阈值输入框。
  const threshold = simple.getByLabel('波动上限',{exact:true});
  const paths = { power:'Tables\\1D Results\\Power', efficiency:'Tables\\1D Results\\EFF' };
  for (const [label,main,other,pct] of [['功率','power','efficiency',10],['效率','efficiency','power',7]]) {
    await button(simple,'设置'+label).click();
    await button(simple,'替换主目标').click();
    assert.equal(await threshold.count(),1);
    await threshold.fill(String(pct));
    await threshold.press('Tab');
    const paired = await exportedDraft();
    assert.equal(paired.targetsList.length,2);
    for (const [quantity,mode] of [[main,'maximize'],[other,'constraint_only']]) {
      const target = paired.targetsList.find(t=>t.quantity===quantity);
      assert.ok(target,quantity);
      assert.equal(target.mode,mode);
      assert.equal(target.path,paths[quantity]);
      assert.equal(target.extractMethod,'time_mean');
      assert.equal(target.constraints.enable,true);
      assert.equal(target.constraints.fluc_type,'relative');
      assert.equal(target.constraints.max_fluc,pct);
      if (quantity===main) assert.equal(paired.algo.bo.objective,target.name);
    }
  }
  // 其他模式共用同一份配置，只改主目标阈值，另一条时域曲线跟随，仍无独立名额。
  await button(simple,'更换路径').click();
  assert.equal(await simple.getByLabel('波动检查结果路径').inputValue(),paths.power);
  await button(simple,'完成').click();
  await page.getByRole('radio',{name:'标准模式',exact:true}).click();
  const drawer = page.locator('.config-workspace-drawer');
  await drawer.getByText('目标与环境',{exact:true}).click();
  const primaryLimit = drawer.locator('.hard-constraint-cell--fluc input');
  await visible(primaryLimit);
  await primaryLimit.fill('7.5');
  await primaryLimit.press('Tab');
  await visible(drawer.getByText(/与主目标共用相对波动上限 7\.5%/));
  await page.getByRole('radio',{name:'完全模式',exact:true}).click();
  assert.deepEqual((await exportedDraft()).targetsList.map(t=>t.constraints.max_fluc),[7.5,7.5]);
  await page.getByRole('radio',{name:'简易模式',exact:true}).click();
  assert.equal(await threshold.inputValue(),'7.5');
  await button(page,'撤销导入').click();
  await visible(page.getByPlaceholder('选择或粘贴 .cst 工程路径'));
  assert.equal(await page.getByPlaceholder('选择或粘贴 .cst 工程路径').inputValue(),'');
  assert.equal(await cap.inputValue(),'43');
  assert.equal(await magic.count(),0);
  assert.equal(await llm.getAttribute('aria-checked'),'true');
  assert.equal(await reuse.getAttribute('aria-checked'),'true');
  assert.deepEqual(writes,[]);
});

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
    await visible(knowledgeBase.getByText('模型文件 ✓', { exact: true }));
    await visible(knowledgeBase.getByText('运行库 ✓', { exact: true }));
    await knowledgeBase.getByRole('button', { name: /^(下载安装|修复模型)$/ }).waitFor({ state: 'hidden' });
  } finally {
    writeFileSync(selection, JSON.stringify({}));
  }
});

flow('13 MAGIC 时间线插入历史点后仍显示当前复核记录', async page => {
  const task = { id: 'timeline', name: '时间线样例' };
  const candidates = Array.from({ length: 45 }, (_, i) => ({ index: i + 1, no: i + 1, feasible: true }));
  const run = { id: 'review', name: '复核样例', task_id: task.id, display_no: 46,
    source_index: 2, origin: 'external', status: 'completed', attempt: 1 };
  const counts = { time: 0, frequency: 0, field: 0, particles: 0 };
  const fixtures = {
    '/api/magic/tasks': [task],
    '/api/magic/runs': { runs: [run] },
    '/api/magic/runs/review': { ...run, counts, catalog: { counts, channels: [], sequences: [], warnings: [] } },
    '/api/magic/tasks/timeline': { task_id: task.id, candidates },
  };
  await page.route(origin + '/api/magic/**', route => {
    const data = fixtures[new URL(route.request().url()).pathname];
    return data && route.request().method() === 'GET'
      ? route.fulfill({ json: data }) : route.fulfill({ status: 400 });
  });
  for (const width of [1024, 420]) {
    await page.setViewportSize({ width, height: 840 });
    await page.goto(origin + '/data-center');
    await button(page, 'MAGIC 工作台').click();
    const dialog = page.getByRole('dialog', { name: 'MAGIC 工作台' });
    await button(dialog, '任务时间线').click();
    await visible(dialog.locator('.mw-record.is-cst').nth(44));
    const current = dialog.locator('.mw-record[aria-current="true"]');
    assert.match(await current.innerText(), /MAGIC #46/);
    assert.ok(await current.evaluate(el => {
      const item = el.getBoundingClientRect(), list = el.parentElement.getBoundingClientRect();
      return item.top >= list.top - 1 && item.bottom <= list.bottom + 1 &&
        item.left >= list.left - 1 && item.right <= list.right + 1;
    }), '当前记录应位于竖向或横向列表可视区');
    assert.equal(await button(dialog, 'MAGIC 原始结果').getAttribute('aria-pressed'), 'true');
  }
});

flow('14 独立转译、保存核对单、目录迁移和一次显式仿真', async page => {
  const starts = [];
  page.on('request', req => {
    if (/\/api\/magic\/runs\/[^/]+\/start$|\/api\/start_optimization$/.test(req.url())) starts.push(req.url());
  });
  await page.goto(origin + '/data-center');
  await button(page, 'CST 转 MAGIC').click();
  const wb = page.getByRole('dialog', {name:'MAGIC 工作台'});
  const source = join(root, 'standalone.cst');
  await wb.getByLabel('待转译 CST 工程路径').fill(source);
  const row = await action(page, 'magic/translations', () => button(wb, '仅转译，检查输入').click());
  assert.equal(row.status, 'ready');
  assert.equal(row.task_id, null);
  const start = button(wb,'运行一次 MAGIC');
  await visible(start);
  assert.equal(await start.isDisabled(), true);
  await button(wb, '几何截面').click();
  await visible(wb.locator('iframe'));
  await button(wb, '工程参数').click();
  await visible(wb.locator('thead th').filter({hasText:'工程值'}));
  await button(wb, 'M3D 原文').click();
  assert.match(await wb.locator('pre').innerText(), /HEADER DEVICE/);
  const deck = await action(page, 'magic/runs/' + row.id + '/export', () => button(wb, '导出 M3D').click());
  assert.deepEqual(readFileSync(deck.path), readFileSync(join(row.archive,'verify.m3d')));
  await button(wb,'求解与归档设置').click();
  const card = page.locator('#sec-magic');
  await visible(card.locator('.mg-state'));
  await button(card,'自动扫描 MAGIC').click();
  await visible(card.locator('.mg-choice').first());
  assert.equal(await card.locator('.mg-choice').count(), 2);
  assert.match(await card.locator('#mg-solver').inputValue(), /magic3d_Dbl.exe$/);
  await action(page, 'magic/installation/verify', () => button(card,'验证识别').click());
  const dest = join(root,'独立归档');
  await card.locator('#mg-root').fill(dest);
  await button(card,'仅保存 MAGIC 设置').click();
  const saved = await action(page, 'settings', () => button(page, '复制并切换').click());
  assert.equal(saved.magic_change.records,1);
  assert.equal(saved.magic_change.exports,1);
  assert.ok(existsSync(join(dest,row.id,'attempt-001','verify.m3d')));
  assert.ok(existsSync(join(row.archive,'verify.m3d')));
  await page.waitForFunction(path => Array.from(document.querySelectorAll('.mg-location code')).some(el=>el.innerText===path), dest);
  await visible(card.getByText(/历史归档目录/));
  await card.locator('.mg-details summary').click();
  await visible(text(card,deck.filename));
  await card.locator('.mg-inventory .n-base-selection').first().click();
  await page.locator('.n-base-select-option').filter({hasText:'独立转译'}).first().click();
  await visible(text(card,'submitted/verify.m3d'));
  await button(card, '返回转译核对').click();
  await visible(start);
  assert.equal(new URL(page.url()).searchParams.get("magic"),row.id);
  assert.equal(await wb.getByLabel("记录范围").inputValue(), "translation");
  assert.equal(await start.isDisabled(),true);
  assert.deepEqual(starts,[]);
  await wb.getByRole('checkbox').click();
  const run = await action(page, 'magic/runs/' + row.id + '/start', () => start.click());
  assert.equal(run.status,'queued');
  await visible(button(wb,'MAGIC 原始结果'));
  assert.equal(starts.length,1);
  assert.equal(await start.count(),0);
  assert.ok(existsSync(join(dest,row.id,'attempt-001','report.json')));
  const report = await action(page, 'magic/runs/' + row.id + '/export', () => button(wb,'导出报告').click());
  assert.equal(report.path, join(dest,'exports',report.filename));
  assert.ok(existsSync(report.path));
  await button(wb,'关闭工作台').click();
  await button(page,'MAGIC 工作台').click();
  await wb.getByLabel('记录范围').selectOption('translation');
  await visible(button(wb,'MAGIC 原始结果'));
  assert.equal(starts.length,1);
});

flow('15 浏览器拖入工程保留快照，桌面拖入只取本机路径', async page => {
  await page.goto(origin + '/data-center');
  await visible(button(page,'CST 转 MAGIC'));
  await page.evaluate(data => {
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(new File([Uint8Array.from(atob(data),c=>c.charCodeAt(0))], '浏览器.cst'));
    document.querySelector('.data-center-container').dispatchEvent(
      new DragEvent('drop', {bubbles:true,cancelable:true,dataTransfer}));
  },readFileSync(join(root,'standalone.cst')).toString('base64'));
  const wb = page.getByRole('dialog', {name:'MAGIC 工作台'});
  await visible(wb.locator('.mt-file'));
  const row = await action(page,'magic/translations/file', () => button(wb,'仅转译，检查输入').click());
  assert.equal(row.status,'ready');
  assert.equal(row.source_path,join(row.archive,'source','浏览器.cst'));
  assert.equal(createHash('sha256').update(readFileSync(row.source_path)).digest('hex'),row.revision);
  await visible(button(wb, '运行一次 MAGIC'));
  const source = join(root, 'standalone.cst');
  await page.evaluate(path => window.dispatchEvent(new CustomEvent('hpm-cst-dropped',{detail:{path}})), source);
  assert.equal(await wb.getByLabel('待转译 CST 工程路径').inputValue(),source);
  assert.equal(await button(wb, '运行一次 MAGIC').count(),0);
});
