const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('../.ui-test/node_modules/jsdom');

const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'views/dashboard/index.html'), 'utf8');
const script = fs.readFileSync(path.join(root, 'views/dashboard/app.js'), 'utf8');
const session = 'test:GroupMessage:1';
const otherSession = 'test:GroupMessage:2';
const unsafeName = '<img src=x onerror=alert(1)>';
const clone = value => JSON.parse(JSON.stringify(value));
const initial = () => ({
  running: true, paused: false, version: '0.3.0', csrf: 'fixture-token',
  counts: { channels: 2, live: 1, unknown: 1, pending: 0 },
  sessions: [session], queue: [],
  account: { configured: false, can_bind: true, uid: '', name: '', checked_at: 0 },
  settings: { check_interval: 120, live_confirmations: 2, offline_confirmations: 3, max_channels: 30, notify_offline: true, admin_only: true, cookie_configured: true, can_save: true, revision: 'original' },
  channels: [
    { uid: 'alice', name: '林间电台', live: true, unknown: false, sessions: [session], last_success: 1700000000, failures: 0, pending: 0 },
    // 查询失败保留上一次直播状态，不能被误计为当前正在直播。
    { uid: 'bob', name: unsafeName, live: true, unknown: true, sessions: [session], last_success: 0, failures: 1, pending: 0 },
  ],
});
const tick = async () => { for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve)); };

async function boot({ data = initial(), missingBridge = false, isolated = false, url = 'https://dashboard.example/views/dashboard/', framed = false, bridgeName = 'AstrBotPluginView', post, get } = {}) {
  const dom = new JSDOM(framed ? '<!doctype html><iframe></iframe>' : html, { url, runScripts: 'outside-only', pretendToBeVisual: true });
  let w = dom.window;
  if (framed) {
    const frame = w.document.querySelector('iframe');
    frame.src = url;
    w = frame.contentWindow;
    w.document.open(); w.document.write(html); w.document.close();
    assert.equal(w.location.hostname, new URL(url).hostname);
    assert.notEqual(w, w.top);
  }
  const calls = [], reads = [], errors = [], network = [];
  let current = clone(data);
  w.addEventListener('error', event => errors.push(event.error || event.message));
  w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
  w.structuredClone = clone;
  w.setInterval = () => 0;
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; };
  for (const key of ['fetch', 'XMLHttpRequest', 'WebSocket']) w[key] = function (...args) { network.push({ key, args }); throw new Error(`测试禁止直接网络调用：${key}`); };
  w.navigator.sendBeacon = (...args) => { network.push({ key: 'sendBeacon', args }); return false; };
  if (isolated) w.history.replaceState = () => { throw new w.DOMException('隔离视图禁止 History API', 'SecurityError'); };
  const controls = { current: () => current, update(value) { current = clone(value); } };
  if (!missingBridge) {
    w[bridgeName] = {
      async ready() { return { isDark: false }; },
      getContext() { return { isDark: false }; },
      onContext() {},
      async apiGet(endpoint) {
        reads.push(endpoint); assert.equal(endpoint, 'status');
        return get ? clone(await get(endpoint, controls)) : clone(current);
      },
      async apiPost(endpoint, body) {
        calls.push({ endpoint, body: clone(body) });
        assert.equal(body.csrf, current.csrf, '每个写操作必须携带最近状态中的 CSRF');
        if (post) return clone(await post(endpoint, clone(body), controls));
        if (endpoint === 'query') return { live: true, title: '<script>unsafe</script>' };
        if (endpoint === 'settings') { current.settings = { ...current.settings, ...body, revision: 'saved' }; return { ok: true, settings: clone(current.settings) }; }
        if (endpoint === 'subscribe') return { ok: true, added: true, unknown: true };
        if (endpoint === 'account') {
          if (body.action === 'bind') current.account = { configured: true, can_bind: true, uid: 'me01', name: '我的快手', checked_at: 1700000000 };
          if (body.action === 'unbind') current.account = { configured: false, can_bind: true, uid: '', name: '', checked_at: 0 };
          if (body.action === 'refresh') current.account = { ...current.account, checked_at: 1700000100 };
          return { ok: true, account: clone(current.account) };
        }
        if (endpoint === 'follows') {
          const items = [
            { uid: 'alice', name: '林间电台', live: true, title: '今晚直播' },
            { uid: 'carol', name: unsafeName, live: true, title: '<b>unsafe</b>' },
            { uid: 'dave', name: '慢生活', live: false, title: '' },
          ].map(item => {
            const c = current.channels.find(c => c.uid === item.uid);
            return { ...item, monitored: Boolean(c), sessions: c ? [...c.sessions] : [] };
          });
          return { ok: true, items, total: items.length, live: 2, partial: false, warning: '', account: clone(current.account) };
        }
        if (endpoint === 'subscribe_many') {
          const added = [], existing = [];
          for (const uid of body.uids) {
            let c = current.channels.find(c => c.uid === uid);
            if (c && c.sessions.includes(body.session)) { existing.push(uid); continue; }
            if (!c) { c = { uid, name: uid, live: true, unknown: false, sessions: [], last_success: 0, failures: 0, pending: 0 }; current.channels.push(c); }
            c.sessions.push(body.session); added.push(uid);
          }
          current.counts.channels = current.channels.length;
          return { ok: true, added, existing, unknown: [], errors: [] };
        }
        if (endpoint === 'remove') {
          current.channels.forEach(c => { if (c.uid === body.uid) c.sessions = c.sessions.filter(s => s !== body.session); });
          current.channels = current.channels.filter(c => c.sessions.length);
          current.counts.channels = current.channels.length;
          return { ok: true, removed: true };
        }
        throw new Error(`unexpected endpoint: ${endpoint}`);
      },
    };
  }
  w.eval(script);
  await tick();
  const $ = selector => w.document.querySelector(selector);
  return { dom, w, calls, reads, errors, network, $, ...controls };
}

function cards(f) { return [...f.w.document.querySelectorAll('.channel-card')]; }
function card(f, uid) { const found = cards(f).find(c => [...c.querySelectorAll('.mono')].some(el => el.textContent === uid)); assert.ok(found, `必须显示主播 ${uid}`); return found; }
function queryButton(f, uid = 'alice') { const button = card(f, uid).querySelector('.channel-actions button'); assert.ok(button, '主播必须提供状态查询按钮'); return button; }
function edit(f, selector, value) {
  const input = f.$(selector); assert.ok(input, `缺少输入项 ${selector}`);
  if (input.type === 'checkbox') input.checked = value; else input.value = value;
  input.dispatchEvent(new f.w.Event('input', { bubbles: true }));
}
function submit(f, selector) { f.$(selector).dispatchEvent(new f.w.Event('submit', { bubbles: true, cancelable: true })); }
async function reload(f, data) { if (data) f.update(data); f.$('#refresh').click(); await tick(); }
function posts(f, endpoint) { return f.calls.filter(c => c.endpoint === endpoint); }
function toastText(f) { return f.$('#toast-region').textContent; }

let passed = 0, failed = 0;
async function scenario(name, options, run) {
  let f;
  try {
    f = await boot(options); await run(f);
    assert.deepEqual(f.errors, [], '页面不应产生未捕获脚本错误');
    assert.deepEqual(f.network, [], '视图应仅通过宿主桥接或本地合成数据交互');
    passed++; console.log(`通过：${name}`);
  } catch (error) { failed++; console.error(`失败：${name}\n${error.stack}`); }
  finally { f?.dom.window.close(); }
}

(async () => {
  await scenario('核心 DOM 唯一，默认订阅页与隔离宿主导航', { isolated: true }, async f => {
    for (const id of ['nav-channels', 'nav-discover', 'nav-overview', 'nav-settings', 'channel-list', 'add-dialog', 'confirm-dialog', 'unbind-dialog', 'account-form', 'follow-list', 'settings-form', 'global-error', 'toast-region']) assert.equal(f.w.document.querySelectorAll(`#${id}`).length, 1, `${id} 必须唯一`);
    assert.equal(f.$('#page-channels').hidden, false, '默认应展示订阅页');
    assert.equal(f.$('#page-discover').hidden, true);
    assert.equal(f.$('#page-overview').hidden, true);
    assert.equal(f.$('#page-settings').hidden, true);
    assert.equal(f.$('#nav-channels').getAttribute('aria-selected'), 'true');
    assert.equal(f.$('#nav-channels').tabIndex, 0);
    f.$('#nav-settings').click();
    assert.equal(f.$('#page-settings').hidden, false);
    assert.equal(f.$('#page-channels').hidden, true);
    f.$('#nav-discover').click();
    assert.equal(f.$('#page-discover').hidden, false);
    assert.equal(f.$('#page-settings').hidden, true);
    f.$('#nav-channels').click();
    assert.equal(f.$('#page-channels').hidden, false);
  });

  await scenario('统计、未知状态与主播文案 XSS', {}, async f => {
    assert.equal(f.$('#count-channels').textContent, '2');
    assert.equal(f.$('#count-live').textContent, '1');
    assert.equal(f.$('#count-unknown').textContent, '1');
    assert.equal(f.$('#cookie-state').textContent, '已配置');
    assert.equal(f.$('#channel-list').getAttribute('aria-busy'), 'false');
    assert.ok(card(f, 'bob').textContent.includes('状态未知'));
    assert.ok(!card(f, 'bob').textContent.includes('未开播'));
    for (const selector of ['#channel-list', '#recent-list']) {
      assert.ok(f.$(selector).textContent.includes(unsafeName));
      assert.equal(f.$(selector).querySelector('img, script, [onerror]'), null);
    }
  });

  await scenario('直播与未知筛选、搜索、无匹配空状态', {}, async f => {
    f.$('#nav-channels').click();
    f.$('[data-filter="unknown"]').click();
    assert.equal(cards(f).length, 1); card(f, 'bob');
    f.$('[data-filter="live"]').click();
    assert.equal(cards(f).length, 1); card(f, 'alice');
    assert.equal(f.$('[data-filter="live"]').getAttribute('aria-pressed'), 'true');
    f.$('[data-filter="all"]').click();
    edit(f, '#search', ' ALICE '); assert.equal(cards(f).length, 1); card(f, 'alice');
    edit(f, '#search', '不存在的主播'); assert.equal(cards(f).length, 0);
    assert.ok(f.$('#channel-list .empty-state'));
    assert.ok(f.$('#channel-list').textContent.includes('搜索'));
    assert.equal(f.$('#count-channels').textContent, '2', '筛选不能改写总订阅统计');
  });

  await scenario('查询通过桥接、保留缓存提示并转义返回标题', {}, async f => {
    queryButton(f).click(); await tick();
    assert.deepEqual(posts(f, 'query').map(c => c.body), [{ target: 'alice', csrf: 'fixture-token' }]);
    const result = card(f, 'alice').querySelector('.query-result');
    assert.ok(result.textContent.includes('<script>unsafe</script>'));
    assert.ok(result.textContent.includes('当前直播中'));
    assert.ok(result.textContent.includes('30 秒'));
    assert.ok(result.textContent.includes('不推进确认次数'));
    assert.equal(result.querySelector('script'), null);
  });

  await scenario('添加仅选择已登记会话、取消不提交、未知状态订阅有反馈', {}, async f => {
    f.$('#add-top').click();
    assert.ok(f.$('#add-dialog').open);
    assert.equal(f.$('#add-session').tagName, 'SELECT');
    assert.deepEqual([...f.$('#add-session').options].map(o => o.value), [session]);
    f.$('[data-close="add-dialog"]').click();
    assert.equal(f.$('#add-dialog').open, false); assert.equal(f.calls.length, 0);
    f.$('#add-top').click();
    f.$('#add-target').value = 'https://live.kuaishou.com/u/carol';
    submit(f, '#add-form'); await tick();
    assert.equal(f.$('#add-dialog').open, false);
    assert.deepEqual(posts(f, 'subscribe').map(c => c.body), [{ target: 'https://live.kuaishou.com/u/carol', session, csrf: 'fixture-token' }]);
    assert.ok(toastText(f).includes('已保存')); assert.ok(toastText(f).includes('状态未知'));
  });

  const scoped = initial(); scoped.sessions.push(otherSession); scoped.channels[0].sessions.push(otherSession);
  await scenario('取消订阅必须确认，取消弹窗无写入且仅移除所选会话', { data: scoped }, async f => {
    card(f, 'alice').querySelector('.session-row button').click();
    assert.ok(f.$('#confirm-dialog').open); assert.equal(posts(f, 'remove').length, 0);
    assert.ok(f.$('#confirm-copy').textContent.includes(session));
    f.$('[data-close="confirm-dialog"]').click();
    assert.equal(f.$('#confirm-dialog').open, false); assert.equal(posts(f, 'remove').length, 0);
    card(f, 'alice').querySelector('.session-row button').click(); f.$('#confirm-remove').click(); await tick();
    assert.deepEqual(posts(f, 'remove').map(c => c.body), [{ uid: 'alice', session, csrf: 'fixture-token' }]);
    assert.equal(f.$('#confirm-dialog').open, false);
    assert.equal(card(f, 'alice').querySelectorAll('.session-row').length, 1);
    assert.ok(card(f, 'alice').querySelector('.session-row').textContent.includes(otherSession));
    card(f, 'bob');
  });

  await scenario('设置草稿保留原 revision，保存字段白名单且不传凭据', {}, async f => {
    f.$('#nav-settings').click(); edit(f, '#check-interval', '180'); edit(f, '#notify-offline', false);
    const updated = initial(); updated.settings.revision = 'changed-elsewhere'; updated.settings.check_interval = 150;
    await reload(f, updated); assert.equal(f.$('#check-interval').value, '180');
    submit(f, '#settings-form'); await tick();
    assert.deepEqual(posts(f, 'settings').map(c => c.body), [{ revision: 'original', check_interval: 180, live_confirmations: 2, offline_confirmations: 3, max_channels: 30, notify_offline: false, admin_only: true, csrf: 'fixture-token' }]);
    assert.ok(!('kuaishou_cookie' in posts(f, 'settings')[0].body));
    assert.ok(f.$('#save-settings').disabled); assert.ok(f.$('#discard-settings').disabled);
    assert.equal(f.$('#notify-offline').checked, false);
    assert.ok(toastText(f).includes('已保存'));
    edit(f, '#check-interval', '240'); f.$('#discard-settings').click();
    assert.equal(f.$('#check-interval').value, '180'); assert.ok(f.$('#save-settings').disabled);
  });

  await scenario('撤销采用最新服务端配置和 revision，再编辑可正常保存', {}, async f => {
    edit(f, '#check-interval', '180');
    const updated = initial(); updated.settings.revision = 'changed-elsewhere'; updated.settings.check_interval = 150;
    await reload(f, updated); assert.equal(f.$('#check-interval').value, '180');
    f.$('#discard-settings').click(); assert.equal(f.$('#check-interval').value, '150');
    assert.ok(f.$('#save-settings').disabled); assert.ok(f.$('#discard-settings').disabled);
    edit(f, '#check-interval', '240'); submit(f, '#settings-form'); await tick();
    assert.equal(posts(f, 'settings')[0].body.revision, 'changed-elsewhere');
    assert.equal(posts(f, 'settings')[0].body.check_interval, 240);
    f.$('[data-theme-choice="amoled"]').click();
    assert.equal(f.w.document.documentElement.dataset.resolvedTheme, 'amoled');
  });

  await scenario('设置冲突错误保留草稿，不伪报成功且错误文案转义', { post: async () => ({ error: '配置已改变 <img src=x onerror=alert(1)>' }) }, async f => {
    edit(f, '#check-interval', '180'); submit(f, '#settings-form'); await tick();
    assert.equal(f.$('#check-interval').value, '180'); assert.equal(f.$('#discard-settings').disabled, false);
    assert.equal(f.$('#save-settings').disabled, false);
    assert.ok(toastText(f).includes('配置已改变 <img src=x onerror=alert(1)>'));
    assert.ok(!toastText(f).includes('已保存'));
    assert.equal(f.$('#toast-region img'), null);
  });

  const warning = '设置已保存并生效，但监控数据保存失败，监控和通知已暂停。请检查数据目录后重载插件。';
  await scenario('设置后阶段 warning 仍视为保存成功，刷新暂停且显示警告', { post: async (endpoint, body, c) => {
    assert.equal(endpoint, 'settings');
    const updated = clone(c.current()); updated.paused = true;
    updated.settings = { ...updated.settings, check_interval: body.check_interval, revision: 'saved-with-warning' };
    c.update(updated); return { ok: true, warning, paused: true, settings: updated.settings };
  } }, async f => {
    edit(f, '#check-interval', '180'); submit(f, '#settings-form'); await tick();
    assert.equal(posts(f, 'settings').length, 1); assert.ok(f.reads.length >= 2);
    assert.ok(toastText(f).includes(warning)); assert.ok(!toastText(f).includes('操作失败'));
    assert.equal(f.$('#global-error').hidden, true);
    assert.equal(f.$('#check-interval').value, '180'); assert.ok(f.$('#discard-settings').disabled);
    assert.ok(f.$('#settings-fields').disabled); assert.ok(f.$('#save-settings').disabled);
    assert.ok(f.$('#add-top').disabled); assert.equal(f.$('#hero-title').textContent, '监控已暂停');
    assert.ok(queryButton(f).disabled); assert.ok(card(f, 'alice').querySelector('.session-row button').disabled);
  });

  await scenario('缺少桥接明确错误并禁止写入', { missingBridge: true }, async f => {
    assert.equal(f.$('#global-error').hidden, false);
    assert.ok(f.$('#global-error').textContent.includes('AstrBot'));
    assert.ok(f.$('#add-top').disabled); assert.ok(f.$('#settings-fields').disabled); assert.ok(f.$('#save-settings').disabled);
    f.$('#add-top').click(); assert.equal(f.$('#add-dialog').open, false);
    assert.equal(f.calls.length, 0); assert.equal(f.$('#preview-banner').hidden, true);
  });

  await scenario('兼容 AstrBotPluginPage 桥接入口', { bridgeName: 'AstrBotPluginPage' }, async f => {
    assert.equal(f.$('#global-error').hidden, true); assert.equal(cards(f).length, 2);
    queryButton(f).click(); await tick(); assert.equal(posts(f, 'query').length, 1);
  });

  let denied = true;
  await scenario('宿主鉴权失败时保持禁用，后续刷新可恢复', { get: async (endpoint, c) => denied ? { error: '请先登录 AstrBot' } : c.current() }, async f => {
    assert.equal(f.$('#global-error').hidden, false); assert.ok(f.$('#add-top').disabled);
    assert.ok(f.$('#settings-fields').disabled); assert.equal(cards(f).length, 0);
    denied = false; await reload(f);
    assert.equal(f.$('#global-error').hidden, true); assert.equal(cards(f).length, 2); assert.equal(f.$('#add-top').disabled, false);
  });

  const empty = initial(); empty.channels = []; empty.sessions = []; empty.counts = { channels: 0, live: 0, unknown: 0, pending: 0 };
  await scenario('真正空状态引导聊天登记，禁止无目标会话提交', { data: empty }, async f => {
    assert.equal(cards(f).length, 0); assert.ok(f.$('#channel-list .empty-state'));
    assert.ok(f.$('#channel-list').textContent.includes('聊天')); assert.equal(f.$('#count-channels').textContent, '0');
    assert.ok(f.$('#queue-list').textContent.includes('没有待发送'));
    f.$('#add-top').click(); assert.ok(f.$('#add-dialog').open);
    assert.ok(f.$('#add-submit').disabled); assert.equal(f.$('#add-session').value, '');
    f.$('#add-target').value = 'carol'; f.$('#add-submit').click(); await tick(); assert.equal(f.calls.length, 0);
  });

  const readOnly = initial(); readOnly.settings.can_save = false;
  await scenario('can_save=false 仅禁用设置，保留查询且不暴露 Cookie 输入', { data: readOnly }, async f => {
    assert.ok(f.$('#settings-fields').disabled); assert.ok(f.$('#save-settings').disabled);
    assert.ok(f.$('#check-interval').matches(':disabled'));
    assert.ok(f.$('#save-state').textContent.includes('AstrBot'));
    assert.equal(f.$('[name="kuaishou_cookie"]'), null);
    f.$('#save-settings').click(); await tick(); assert.equal(posts(f, 'settings').length, 0);
    queryButton(f).click(); await tick(); assert.equal(posts(f, 'query').length, 1);
  });

  const paused = initial(); paused.paused = true;
  await scenario('初始暂停状态禁止订阅、设置、查询和取消写入', { data: paused }, async f => {
    assert.ok(f.$('#add-top').disabled); assert.ok(f.$('#settings-fields').disabled); assert.ok(f.$('#save-settings').disabled);
    assert.equal(f.$('#hero-tag').textContent, '数据保护已触发');
    for (const button of f.w.document.querySelectorAll('.session-row button, .channel-actions button')) { assert.ok(button.disabled); button.click(); }
    f.$('#add-top').click(); f.$('#save-settings').click(); await tick();
    assert.equal(f.$('#add-dialog').open, false); assert.equal(f.calls.length, 0);
  });

  await scenario('添加弹窗打开后刷新为暂停，仍禁止提交', {}, async f => {
    f.$('#add-top').click(); f.$('#add-target').value = 'carol'; await reload(f, paused);
    f.$('#add-submit').click(); await tick(); assert.equal(posts(f, 'subscribe').length, 0, '不能绕过最新暂停状态提交已打开弹窗');
  });

  await scenario('取消确认打开后刷新为暂停，仍禁止移除', {}, async f => {
    card(f, 'alice').querySelector('.session-row button').click(); await reload(f, paused);
    f.$('#confirm-remove').click(); await tick(); assert.equal(posts(f, 'remove').length, 0, '不能绕过最新暂停状态确认取消');
  });

  let finishQuery;
  await scenario('请求未完成时拦截跨卡片重复操作', { post: () => new Promise(resolve => { finishQuery = resolve; }) }, async f => {
    queryButton(f, 'alice').click(); queryButton(f, 'bob').click();
    assert.equal(posts(f, 'query').length, 1);
    finishQuery({ live: false, title: '查询完成' }); await tick();
    assert.ok(card(f, 'alice').querySelector('.query-result').textContent.includes('当前未开播'));
    assert.equal(queryButton(f, 'alice').disabled, false);
  });

  await scenario('关注筛选未绑定状态引导绑定并禁用读取', {}, async f => {
    f.$('#nav-discover').click();
    assert.equal(f.$('#account-state').textContent, '未绑定');
    assert.equal(f.$('#account-form').hidden, false);
    assert.equal(f.$('#account-bound').hidden, true);
    assert.ok(f.$('#follows-refresh').disabled);
    assert.ok(f.$('#follow-subscribe-selected').disabled);
    assert.equal(f.$('#follow-subscribe-selected').textContent, '订阅所选 (0)');
    assert.ok(f.$('#follows-status').textContent.includes('绑定'));
    assert.equal(f.calls.length, 0);
    assert.equal(f.w.document.querySelector('[name="kuaishou_cookie"]'), null);
  });

  await scenario('绑定账号后自动读取关注并筛选批量订阅', {}, async f => {
    f.$('#nav-discover').click();
    edit(f, '#account-cookie', 'synthetic-cookie-input');
    submit(f, '#account-form'); await tick();
    assert.deepEqual(posts(f, 'account')[0].body, { action: 'bind', cookie: 'synthetic-cookie-input', csrf: 'fixture-token' });
    assert.equal(f.$('#account-cookie').value, '');
    assert.equal(f.$('#account-state').textContent, '已绑定');
    assert.equal(f.$('#account-name').textContent, '我的快手');
    assert.equal(f.$('#account-bound').hidden, false);
    assert.equal(f.$('#account-form').hidden, true);
    assert.equal(posts(f, 'follows').length, 1);
    assert.equal(posts(f, 'follows')[0].body.refresh, true);
    const list = f.$('#follow-list');
    assert.ok(list.textContent.includes('林间电台'));
    assert.ok(list.textContent.includes(unsafeName));
    assert.equal(list.querySelector('img, script, b'), null);
    assert.ok(f.$('#follows-summary').textContent.includes('共 3 位关注'));
    f.$('[data-follow-filter="live"]').click();
    assert.equal(list.querySelectorAll('.follow-item').length, 2);
    edit(f, '#follow-search', 'img');
    assert.equal(list.querySelectorAll('.follow-item').length, 1);
    assert.ok(list.textContent.includes(unsafeName));
    assert.equal(list.querySelector('img, script'), null);
    edit(f, '#follow-search', '');
    f.$('[data-follow-filter="unmonitored"]').click();
    assert.equal(list.querySelectorAll('.follow-item').length, 2);
    const selectAll = f.$('#follow-select-all');
    selectAll.checked = true; selectAll.dispatchEvent(new f.w.Event('change', { bubbles: true })); await tick();
    assert.equal(f.$('#follow-subscribe-selected').textContent, '订阅所选 (2)');
    f.$('#follow-subscribe-selected').click(); await tick();
    const batch = posts(f, 'subscribe_many')[0];
    assert.deepEqual(batch.body, { uids: ['carol', 'dave'], session, csrf: 'fixture-token' });
    assert.ok(toastText(f).includes('已订阅 2 位主播'));
    assert.equal(f.$('#follow-subscribe-selected').textContent, '订阅所选 (0)');
    assert.ok(card(f, 'carol'));
  });

  const bound = initial();
  bound.account = { configured: true, can_bind: true, uid: 'me01', name: '我的快手', checked_at: 1700000000 };
  await scenario('已绑定账号读取关注、单条订阅、刷新与解除绑定', { data: bound }, async f => {
    f.$('#nav-discover').click(); await tick();
    assert.equal(posts(f, 'follows').length, 1);
    assert.equal(posts(f, 'follows')[0].body.refresh, false);
    assert.ok(f.$('#account-meta').textContent.includes('me01'));
    assert.equal(f.$('#account-form').hidden, true);
    const rows = [...f.w.document.querySelectorAll('.follow-item')];
    const alice = rows.find(el => el.textContent.includes('林间电台'));
    assert.ok(alice.querySelector('button').disabled && alice.querySelector('button').textContent === '已订阅');
    const dave = rows.find(el => el.textContent.includes('慢生活'));
    dave.querySelector('button').click(); await tick();
    assert.deepEqual(posts(f, 'subscribe').map(c => c.body), [{ target: 'dave', session, csrf: 'fixture-token' }]);
    const beforeRefresh = posts(f, 'follows').length;
    f.$('#follows-refresh').click(); await tick();
    assert.ok(posts(f, 'follows').length > beforeRefresh);
    assert.equal(posts(f, 'follows').slice(-1)[0].body.refresh, true);
    f.$('#account-unbind').click();
    assert.ok(f.$('#unbind-dialog').open);
    f.$('#confirm-unbind').click(); await tick();
    assert.deepEqual(posts(f, 'account').map(c => c.body.action).slice(-1), ['unbind']);
    assert.equal(f.$('#unbind-dialog').open, false);
    assert.equal(f.$('#account-state').textContent, '未绑定');
    assert.equal(f.$('#account-form').hidden, false);
    assert.ok(f.$('#follows-status').textContent.includes('绑定'));
  });

  const pausedBound = initial();
  pausedBound.paused = true;
  pausedBound.account = { configured: true, can_bind: true, uid: 'me01', name: '我的快手', checked_at: 1700000000 };
  await scenario('暂停时禁止账号与关注订阅操作', { data: pausedBound }, async f => {
    f.$('#nav-discover').click(); await tick();
    assert.equal(posts(f, 'follows').length, 0);
    assert.ok(f.$('#account-bind').disabled); assert.ok(f.$('#account-refresh').disabled);
    assert.ok(f.$('#account-unbind').disabled); assert.ok(f.$('#follows-refresh').disabled);
    assert.ok(f.$('#follow-session').disabled); assert.ok(f.$('#follow-subscribe-selected').disabled);
  });

  const noSave = initial();
  noSave.account = { configured: false, can_bind: false, uid: '', name: '', checked_at: 0 };
  await scenario('配置只读时禁用账号绑定并提示原生配置页', { data: noSave }, async f => {
    f.$('#nav-discover').click();
    assert.ok(f.$('#account-bind').disabled); assert.ok(f.$('#account-cookie').disabled);
    assert.equal(f.$('#account-hint').hidden, false);
    assert.ok(f.$('#account-hint').textContent.includes('AstrBot'));
    submit(f, '#account-form'); await tick();
    assert.equal(posts(f, 'account').length, 0);
  });

  for (const host of ['127.0.0.1', 'localhost']) {
    await scenario(`${host} 顶层 demo 使用合成数据并隔离宿主写入`, { url: `http://${host}:18762/?demo=1` }, async f => {
      assert.equal(f.$('#preview-banner').hidden, false); assert.ok(f.$('#preview-banner').textContent.includes('合成数据'));
      assert.equal(cards(f).length, 3); assert.equal(f.$('#cookie-state').textContent, '未配置');
      queryButton(f, 'demo_alice').click(); await tick();
      assert.ok(card(f, 'demo_alice').querySelector('.query-result').textContent.includes('合成'));
      f.$('#add-top').click(); f.$('#add-target').value = '本地演示'; submit(f, '#add-form'); await tick();
      assert.equal(cards(f).length, 4);
      edit(f, '#check-interval', '180'); submit(f, '#settings-form'); await tick(); assert.equal(f.$('#check-interval').value, '180');
      assert.equal(f.calls.length, 0); assert.equal(f.reads.length, 0);
    });
  }

  for (const [name, options] of [
    ['远端来源', { url: 'https://dashboard.example/?demo=1' }],
    ['相似但非回环主机', { url: 'http://localhost.example/?demo=1' }],
    ['未显式开启', { url: 'http://127.0.0.1:18762/?demo=0' }],
    ['回环来源 iframe', { url: 'http://127.0.0.1:18762/?demo=1', framed: true }],
  ]) {
    await scenario(`${name} 不允许 demo 绕过宿主桥接`, { ...options, missingBridge: true }, async f => {
      assert.equal(f.$('#preview-banner').hidden, true); assert.equal(f.$('#global-error').hidden, false);
      assert.ok(f.$('#add-top').disabled); assert.equal(cards(f).length, 0);
    });
  }

  await scenario('demo 关注筛选使用合成账号与数据', { url: 'http://127.0.0.1:18762/?demo=1' }, async f => {
    f.$('#nav-discover').click();
    edit(f, '#account-cookie', 'demo-cookie');
    submit(f, '#account-form'); await tick();
    assert.equal(f.$('#account-state').textContent, '已绑定');
    assert.equal(f.$('#account-name').textContent, '演示账号');
    assert.ok(f.$('#follow-list').textContent.includes('山顶放映厅'));
    assert.equal(f.$('#follow-list').querySelector('img, script'), null);
    f.$('[data-follow-filter="unmonitored"]').click();
    const rows = [...f.w.document.querySelectorAll('.follow-item')];
    assert.equal(rows.length, 2);
    const check = rows[0].querySelector('.follow-check');
    check.checked = true; check.dispatchEvent(new f.w.Event('change', { bubbles: true })); await tick();
    f.$('#follow-subscribe-selected').click(); await tick();
    assert.ok(toastText(f).includes('已订阅 1 位主播'));
    assert.equal(f.calls.length, 0); assert.equal(f.reads.length, 0);
  });

  console.log(`DOM 交互回归：${passed} 通过，${failed} 失败（jsdom 与模拟桥接；不包含浏览器渲染或 AstrBot 实际加载）`);
  if (failed) process.exitCode = 1;
})().catch(error => { console.error(error); process.exitCode = 1; });
