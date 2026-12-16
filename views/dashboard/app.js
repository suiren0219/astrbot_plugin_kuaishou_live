const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const demo = new URLSearchParams(location.search).get('demo') === '1' && ['127.0.0.1', 'localhost'].includes(location.hostname) && window === window.top;
const state = { data: null, csrf: '', settingsRevision: '', page: 'channels', filter: 'all', search: '', busy: false, refreshing: false, dirty: false, theme: 'dark', removal: null };
const pageCopy = {
  channels: ['我的订阅', '查看直播状态，管理接收提醒的会话。'],
  overview: ['监控概览', '查看运行状态、最近检测和通知队列。'],
  settings: ['监控设置', '调整检测间隔、确认次数和通知方式。'],
};
const themes = ['system', 'light', 'dark', 'amoled'];
const fmt = value => value ? new Date(value * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '尚无记录';
function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function icon(name) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  el.setAttribute('class', 'icon'); el.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(el.namespaceURI, 'use'); use.setAttribute('href', `#i-${name}`); el.append(use); return el;
}
function status(channel) {
  return channel.unknown ? ['状态未知', 'tag-amber'] : channel.live ? ['直播中', 'tag-green'] : ['未开播', ''];
}
function badge(channel) { const [label, style] = status(channel); return node('span', label, `tag ${style}`); }
function toast(message, error = false) {
  const el = node('div', message, `toast${error ? ' error' : ''}`); $('#toast-region').append(el); setTimeout(() => el.remove(), 6500);
}
function theme(value) {
  state.theme = themes.includes(value) ? value : 'system';
  const hostDark = bridge?.getContext?.()?.isDark;
  const dark = typeof hostDark === 'boolean' ? hostDark : matchMedia('(prefers-color-scheme:dark)').matches;
  document.documentElement.dataset.resolvedTheme = state.theme === 'system' ? (dark ? 'dark' : 'light') : state.theme;
  document.documentElement.dataset.theme = state.theme;
  $$('[data-theme-choice]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.themeChoice === state.theme)));
}
function go(page) {
  if (!pageCopy[page]) page = 'channels'; state.page = page;
  $$('.page').forEach(el => { el.hidden = el.id !== `page-${page}`; });
  $$('.nav-item').forEach(el => { const active = el.dataset.go === page; el.setAttribute('aria-selected', String(active)); el.tabIndex = active ? 0 : -1; });
  $('#page-title').textContent = pageCopy[page][0]; $('#page-description').textContent = pageCopy[page][1];
  try { history.replaceState(null, '', `#${page}`); } catch { /* 宿主的隔离 iframe 可禁止 History API。 */ }
}
function showError(message) {
  const el = $('#global-error'); el.textContent = message; el.hidden = !message;
  $('#connection').textContent = message ? '连接异常' : '已同步'; $('#connection').classList.toggle('online', !message);
}
async function api(method, endpoint, body = {}) {
  if (demo) return demoApi(method, endpoint, body);
  if (!bridge) throw new Error('请从 AstrBot 后台 → 插件 → 快手直播监控 → 可视化视图 打开。');
  const result = method === 'GET' ? await bridge.apiGet(endpoint) : await bridge.apiPost(endpoint, { ...body, csrf: state.csrf });
  if (!result || typeof result !== 'object' || result.error || result.status === 'error') throw new Error(result?.error || result?.message || '服务返回格式异常');
  return result;
}
async function refresh() {
  if (state.refreshing || state.busy) return; state.refreshing = true; $('#refresh').disabled = true;
  try {
    const data = await api('GET', 'status');
    if (!Array.isArray(data.channels) || !data.settings || !data.counts || !Array.isArray(data.sessions)) throw new Error('面板数据不完整，请刷新后重试。');
    state.data = data; state.csrf = data.csrf; render(); showError('');
  } catch (error) { showError(error.message || '读取失败，请刷新重试。'); }
  finally { state.refreshing = false; $('#refresh').disabled = false; }
}
async function action(button, callback) {
  if (state.busy) return; state.busy = true;
  if (button) button.disabled = true;
  try { await callback(); }
  catch (error) { toast(error.message || '操作失败，请稍后重试。', true); }
  finally { state.busy = false; if (button) button.disabled = false; }
}
function render() {
  const d = state.data, cfg = d.settings;
  $('#version').textContent = `v${d.version}`;
  const bad = d.paused || !d.running;
  $('#hero').classList.toggle('warning', bad);
  $('#hero-tag').textContent = d.paused ? '数据保护已触发' : d.running ? '自动监控中' : '监控未运行';
  $('#hero-title').textContent = d.paused ? '监控已暂停' : d.running ? '正在为你留意' : '等待监控启动';
  $('#hero-description').textContent = d.paused ? '检查数据目录和插件日志，修复后重新加载。' : d.counts.channels ? `正在关注 ${d.counts.channels} 位主播，状态变化确认后发送提醒。` : '先在目标会话登记首位主播，再从这里管理订阅。';
  $('#hero-interval').textContent = `${cfg.check_interval} 秒`;
  $('#hero-last').textContent = fmt(Math.max(0, ...d.channels.map(c => c.last_success || 0)));
  ['channels', 'live', 'unknown', 'pending'].forEach(key => { $(`#count-${key}`).textContent = d.counts[key]; });
  $('#live-checks').textContent = `${cfg.live_confirmations} 次`; $('#offline-checks').textContent = `${cfg.offline_confirmations} 次`;
  $('#live-rule').textContent = `连续 ${cfg.live_confirmations} 次有效检测后通知`;
  $('#offline-rule').textContent = cfg.notify_offline ? `连续 ${cfg.offline_confirmations} 次有效检测后通知` : '已关闭关播提醒';
  $('#add-top').disabled = bad;
  const recent = $('#recent-list'); recent.replaceChildren();
  [...d.channels].sort((a, b) => (b.last_success || 0) - (a.last_success || 0)).slice(0, 4).forEach(c => {
    const row = node('div', undefined, 'row'), copy = node('div', undefined, 'row-copy');
    copy.append(node('strong', c.name), node('small', `${c.sessions.length} 个订阅会话 · ${fmt(c.last_success)}`));
    row.append(node('span', c.name.slice(0, 1), 'avatar'), copy, badge(c)); recent.append(row);
  });
  if (!d.channels.length) recent.append(node('p', '还没有订阅，在目标会话发送 /快手直播 订阅 <主播链接> 即可开始。', 'empty'));
  const queue = $('#queue-list'); queue.replaceChildren();
  (d.queue || []).slice(0, 5).forEach(n => {
    const c = d.channels.find(c => c.uid === n.uid); const row = node('div', undefined, 'row'); const copy = node('div', undefined, 'row-copy');
    copy.append(node('strong', `${c?.name || n.uid} · ${n.live ? '开播' : '关播'}`), node('small', `等待 ${Math.max(1, Math.ceil(n.age / 60))} 分钟`));
    row.append(icon('send'), copy, node('span', `${n.remaining} 个会话`, 'tag')); queue.append(row);
  });
  if (!d.queue?.length) queue.append(node('p', '当前没有待发送提醒。', 'empty'));
  renderChannels();
  if (!state.dirty) {
    state.settingsRevision = cfg.revision;
    Object.keys(cfg).forEach(key => { const input = $(`[name="${key}"]`); if (!input) return; if (input.type === 'checkbox') input.checked = cfg[key]; else input.value = cfg[key]; });
    $('#save-state').textContent = cfg.can_save ? '配置已同步' : '请在 AstrBot 原生配置页修改设置';
  }
  const available = Boolean(state.data && state.data.running && !state.data.paused);
  $('#add-top').disabled = !available || state.busy;
  $('#add-submit').disabled = !available || state.busy || !state.data?.sessions?.length || !$('#add-dialog').open;
  $('#confirm-remove').disabled = !available || state.busy || !state.removal || !$('#confirm-dialog').open;
  $('#settings-fields').disabled = !available || !cfg.can_save || state.busy;
  $('#save-settings').disabled = !available || !cfg.can_save || !state.dirty || state.busy;
  $('#discard-settings').disabled = !state.dirty || state.busy;
  $('#cookie-state').textContent = cfg.cookie_configured ? '已配置' : '未配置';
  $('#cookie-state').className = `tag ${cfg.cookie_configured ? 'tag-green' : ''}`;
}
function renderChannels() {
  if (!state.data) return;
  const list = $('#channel-list'); list.replaceChildren(); list.setAttribute('aria-busy', 'false');
  const channels = state.data.channels.filter(c => (state.filter === 'all' || (state.filter === 'live' ? c.live && !c.unknown : state.filter === 'offline' ? c.live === false && !c.unknown : state.filter === 'issues' ? c.failures > 0 : c.unknown)) && `${c.name} ${c.uid}`.toLowerCase().includes(state.search));
  $('#channel-results').textContent = `显示 ${channels.length} / ${state.data.channels.length} 位主播`;
  if (!channels.length) {
    const empty = node('div', undefined, 'empty-state'); empty.append(icon('users'), node('h2', '这里还没有主播'), node('p', state.data.channels.length ? '试试其他筛选条件或搜索词。' : '在目标聊天会话登记首个订阅后，就可以在这里继续管理。')); list.append(empty); return;
  }
  channels.forEach(c => {
    const card = node('article', undefined, 'card channel-card'); const head = node('div', undefined, 'section-heading'); const title = node('div', undefined, 'channel-title'); const copy = node('div');
    copy.append(node('h3', c.name), node('p', c.uid, 'mono')); title.append(node('span', c.name.slice(0, 1), 'avatar'), copy); head.append(title, badge(c)); card.append(head);
    const meta = node('div', undefined, 'channel-meta');
    if (c.unknown) meta.append(node('span', `上次有效状态：${c.live === true ? '直播中' : c.live === false ? '未开播' : '尚未取得'}`, 'last-state'));
    meta.append(node('span', `最近成功 ${fmt(c.last_success)}`), node('span', c.failures ? `连续失败 ${c.failures} 次` : `${c.pending} 个待提醒会话`, c.failures ? 'failure-state' : ''));
    if (c.failures) meta.append(node('span', '最近一次状态更新异常，正在自动重试。', 'failure-state'));
    card.append(meta);
    c.sessions.forEach(s => {
      const row = node('div', undefined, 'session-row'); const remove = node('button', '取消订阅'); remove.type = 'button'; remove.disabled = state.data.paused;
      remove.setAttribute('aria-label', `取消 ${c.name} 在 ${s} 的订阅`);
      remove.addEventListener('click', () => {
        if (!writable()) return;
        state.removal = { uid: c.uid, session: s }; $('#confirm-copy').textContent = `${c.name} → ${s}`; $('#confirm-remove').disabled = false; $('#confirm-dialog').showModal();
      });
      row.append(node('span', s, 'mono'), remove); card.append(row);
    });
    const buttons = node('div', undefined, 'channel-actions'), link = node('a', '直播间', 'text-button');
    link.href = `https://live.kuaishou.com/u/${encodeURIComponent(c.uid)}`; link.target = '_blank'; link.rel = 'noopener noreferrer';
    const query = node('button', '查询当前状态', 'button button-small button-tonal'); query.type = 'button'; query.disabled = state.data.paused;
    query.addEventListener('click', () => action(query, async () => {
      const data = await api('POST', 'query', { target: c.uid });
      let result = $('.query-result', card); if (!result) { result = node('p', undefined, 'query-result'); result.setAttribute('role', 'status'); card.append(result); }
      result.textContent = `${data.live ? '当前直播中' : '当前未开播'}${data.title ? `\n${data.title}` : ''}\n查询结果最多缓存 30 秒，不推进确认次数。`;
    }));
    buttons.append(link, query); card.append(buttons); list.append(card);
  });
}
function openAdd() {
  if (!state.data || !state.data.running || state.data.paused || state.busy) return;
  const select = $('#add-session'); select.replaceChildren();
  state.data.sessions.forEach(s => { const option = node('option', s); option.value = s; select.append(option); });
  if (!state.data.sessions.length) { const option = node('option', '请先通过聊天指令登记目标会话'); option.value = ''; select.append(option); }
  $('#add-submit').disabled = !state.data.sessions.length || state.busy;
  $('#add-error').hidden = true; $('#add-dialog').showModal();
}
function writable() {
  if (!state.data || state.busy) return false;
  return Boolean(state.data.running && !state.data.paused);
}
function guardWrite(button, callback) {
  if (!writable()) {
    toast('监控当前未运行或正在处理操作，请刷新后重试。', true);
    return;
  }
  action(button, callback).then(refresh);
}
$$('[data-go]').forEach(b => b.addEventListener('click', () => go(b.dataset.go)));
$$('.nav-item').forEach(b => b.addEventListener('keydown', e => {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return; e.preventDefault();
  const pages = Object.keys(pageCopy), i = pages.indexOf(state.page); const next = e.key === 'Home' ? 0 : e.key === 'End' ? 2 : (i + (e.key === 'ArrowRight' ? 1 : 2)) % 3;
  go(pages[next]); $(`#nav-${pages[next]}`).focus();
}));
$$('[data-close]').forEach(b => b.addEventListener('click', () => $(`#${b.dataset.close}`).close()));
$$('[data-filter]').forEach(b => b.addEventListener('click', () => { state.filter = b.dataset.filter; $$('[data-filter]').forEach(el => el.setAttribute('aria-pressed', String(el === b))); renderChannels(); }));
$('#search').addEventListener('input', e => { state.search = e.target.value.trim().toLowerCase(); renderChannels(); });
$('#refresh').addEventListener('click', refresh); $('#add-top').addEventListener('click', openAdd);
$('#theme-cycle').addEventListener('click', () => theme(themes[(themes.indexOf(state.theme) + 1) % themes.length]));
$$('[data-theme-choice]').forEach(b => b.addEventListener('click', () => theme(b.dataset.themeChoice)));
$('#discard-settings').addEventListener('click', () => { state.dirty = false; render(); });
$('#settings-form').addEventListener('input', () => { state.dirty = true; $('#discard-settings').disabled = false; $('#save-state').textContent = '有未保存的更改'; $('#save-settings').disabled = false; });
$('#settings-form').addEventListener('submit', e => { e.preventDefault(); if (!writable()) { toast('监控当前未运行，设置未提交。', true); return; } if (!e.target.reportValidity()) return; guardWrite($('#save-settings'), async () => {
  const form = new FormData(e.target), body = { revision: state.settingsRevision };
  ['check_interval', 'live_confirmations', 'offline_confirmations', 'max_channels'].forEach(k => { body[k] = Number(form.get(k)); });
  ['notify_offline', 'admin_only'].forEach(k => { body[k] = form.has(k); });
  const result = await api('POST', 'settings', body); state.dirty = false;
  toast(result.warning || '设置已保存并生效', Boolean(result.warning));
}); });
$('#add-form').addEventListener('submit', e => { e.preventDefault(); if (!writable()) { toast('监控当前未运行，订阅未提交。', true); return; } if (!e.target.reportValidity()) return; guardWrite($('#add-submit'), async () => {
  const result = await api('POST', 'subscribe', { target: $('#add-target').value, session: $('#add-session').value });
  $('#add-dialog').close(); $('#add-target').value = ''; toast(result.unknown ? '订阅已保存，当前状态未知，稍后自动重试。' : result.added ? '订阅已保存，首次检测静默建立基线。' : '该会话已订阅这位主播。');
}); });
$('#confirm-remove').addEventListener('click', () => guardWrite($('#confirm-remove'), async () => {
  if (!state.removal) return; await api('POST', 'remove', state.removal); $('#confirm-dialog').close(); state.removal = null; toast('已取消所选会话的订阅。');
}));
window.addEventListener('beforeunload', e => { if (state.dirty) { e.preventDefault(); e.returnValue = ''; } });
matchMedia('(prefers-color-scheme:dark)').addEventListener('change', () => { if (state.theme === 'system') theme('system'); });

// 仅顶层本地开发预览可启用；合成数据不持久化，不发出网络请求。
let demoData;
function demoApi(method, endpoint, body) {
  if (!demoData) {
    const now = Date.now() / 1000, s = 'qq-bot:GroupMessage:100001';
    demoData = { running: true, paused: false, csrf: 'local-preview-only', version: '0.2.0', sessions: [s, 'qq-bot:FriendMessage:100002'], settings: { check_interval: 120, live_confirmations: 2, offline_confirmations: 3, max_channels: 30, notify_offline: true, admin_only: true, cookie_configured: false, can_save: true, revision: 'demo' }, channels: [
      { uid: 'demo_alice', name: '林间电台', live: true, unknown: false, sessions: [s], last_success: now - 32, failures: 0, pending: 0 },
      { uid: 'demo_bob', name: '小岛日常', live: false, unknown: false, sessions: [s, 'qq-bot:FriendMessage:100002'], last_success: now - 83, failures: 0, pending: 0 },
      { uid: 'demo_cloud', name: '云上旅行', live: true, unknown: true, sessions: [s], last_success: now - 1800, failures: 2, pending: 0 },
    ], queue: [] };
  }
  if (method === 'GET') {
    demoData.counts = { channels: demoData.channels.length, live: demoData.channels.filter(c => c.live && !c.unknown).length, unknown: demoData.channels.filter(c => c.unknown).length, pending: 0 };
    demoData.sessions = [...new Set(demoData.channels.flatMap(c => c.sessions))]; return structuredClone(demoData);
  }
  if (endpoint === 'query') return { live: true, title: '合成示例 · 今天也一起听歌', uid: body.target };
  if (endpoint === 'settings') { demoData.settings = { ...demoData.settings, ...body }; return { ok: true }; }
  if (endpoint === 'remove') { demoData.channels.forEach(c => { if (c.uid === body.uid) c.sessions = c.sessions.filter(s => s !== body.session); }); demoData.channels = demoData.channels.filter(c => c.sessions.length); return { ok: true }; }
  if (endpoint === 'subscribe') {
    const uid = 'demo_added'; let c = demoData.channels.find(c => c.uid === uid); if (!c) { c = { uid, name: '新订阅示例', live: null, unknown: true, sessions: [], last_success: 0, failures: 0, pending: 0 }; demoData.channels.push(c); } if (!c.sessions.includes(body.session)) c.sessions.push(body.session); return { ok: true, added: true, unknown: true };
  }
  throw new Error('不支持的演示操作');
}
async function start() {
  theme('dark'); go(location.hash.slice(1));
  if (demo) $('#preview-banner').hidden = false;
  try { if (!demo) { if (!bridge) throw new Error('请从 AstrBot 后台的插件可视化视图打开此页面。'); await bridge.ready(); bridge.onContext?.(() => { if (state.theme === 'system') theme('system'); }); } await refresh(); }
  catch (error) { showError(error.message || '无法连接 AstrBot 后台。'); }
  setInterval(() => { if (!document.hidden && !state.busy && !$('#add-dialog').open && !$('#confirm-dialog').open) refresh(); }, 20000);
}
start();
