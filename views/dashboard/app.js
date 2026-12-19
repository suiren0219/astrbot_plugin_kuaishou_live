const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const demo = new URLSearchParams(location.search).get('demo') === '1' && ['127.0.0.1', 'localhost'].includes(location.hostname) && window === window.top;
const state = { data: null, csrf: '', settingsRevision: '', page: 'channels', filter: 'all', search: '', busy: false, refreshing: false, dirty: false, theme: 'dark', removal: null, accountEditing: false, follows: null, followsLoaded: false, followsLoading: false, followsError: '', followFilter: 'all', followSearch: '', selectedFollows: new Set(), followSession: '' };
const pageCopy = {
  channels: ['我的订阅', '查看直播状态，管理接收提醒的会话。'],
  discover: ['关注筛选', '绑定自己的快手账号，从关注列表中筛选监控对象。'],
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
  if (page === 'discover' && state.data && state.data.running && !state.data.paused && accountInfo().configured && !state.followsLoaded && !state.followsLoading && !state.followsError) loadFollows(false);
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
async function pullStatus() {
  const data = await api('GET', 'status');
  if (!Array.isArray(data.channels) || !data.settings || !data.counts || !Array.isArray(data.sessions)) throw new Error('面板数据不完整，请刷新后重试。');
  state.data = data; state.csrf = data.csrf; render(); showError('');
}
async function refresh() {
  if (state.refreshing || state.busy) return; state.refreshing = true; $('#refresh').disabled = true;
  try { await pullStatus(); }
  catch (error) { showError(error.message || '读取失败，请刷新重试。'); }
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
  renderAccount();
  renderFollows();
}

function accountInfo() {
  const a = state.data?.account || {};
  return { configured: Boolean(a.configured), can_bind: a.can_bind ?? Boolean(state.data?.settings?.can_save), uid: a.uid || '', name: a.name || '', checked_at: a.checked_at || 0 };
}
function renderAccount() {
  if (!state.data) return;
  const a = accountInfo(), tag = $('#account-state');
  tag.textContent = a.configured ? (a.name ? '已绑定' : '已配置 · 待校验') : '未绑定';
  tag.className = `tag ${a.configured ? (a.name ? 'tag-green' : 'tag-amber') : ''}`;
  $('#account-bound').hidden = !a.configured;
  if (a.configured) {
    $('#account-name').textContent = a.name || '已配置 Cookie（尚未校验）';
    $('#account-avatar').textContent = (a.name || '快').slice(0, 1);
    $('#account-meta').textContent = a.uid ? `principalId ${a.uid}${a.checked_at ? ` · 校验于 ${fmt(a.checked_at)}` : ''}` : '点击「校验账号」读取账号信息。';
  }
  const showForm = !a.configured || state.accountEditing, canWrite = writable();
  $('#account-form').hidden = !showForm;
  $('#account-change').hidden = !a.configured || state.accountEditing;
  $('#account-hint').hidden = a.can_bind;
  $('#account-hint').textContent = a.can_bind ? '' : '当前环境不支持在面板保存配置，请在 AstrBot 原生插件配置页填写或清除 Cookie。';
  ['#account-cookie', '#account-bind'].forEach(sel => { $(sel).disabled = !canWrite || !a.can_bind; });
  ['#account-refresh', '#account-change', '#account-unbind'].forEach(sel => { $(sel).disabled = !canWrite; });
}
function followSession() {
  const sessions = state.data?.sessions || [];
  if (!sessions.includes(state.followSession)) state.followSession = sessions[0] || '';
  return state.followSession;
}
function followItems() {
  const items = Array.isArray(state.follows?.items) ? state.follows.items : [], q = state.followSearch.trim().toLowerCase();
  return items.filter(item => {
    if (q && !`${item.name} ${item.uid}`.toLowerCase().includes(q)) return false;
    if (state.followFilter === 'live') return Boolean(item.live);
    if (state.followFilter === 'offline') return !item.live;
    if (state.followFilter === 'monitored') return Boolean(item.monitored);
    if (state.followFilter === 'unmonitored') return !item.monitored;
    return true;
  });
}
function renderFollows() {
  if (!state.data) return;
  const a = accountInfo(), canWrite = writable(), sessions = state.data.sessions || [], session = followSession();
  const select = $('#follow-session'); select.replaceChildren();
  sessions.forEach(s => { const option = node('option', s); option.value = s; select.append(option); });
  if (!sessions.length) { const option = node('option', '请先通过聊天指令登记目标会话'); option.value = ''; select.append(option); }
  select.value = session; select.disabled = !a.configured || !sessions.length || !canWrite;
  $('#follows-refresh').disabled = !a.configured || !canWrite || state.followsLoading;
  const data = state.follows, summary = $('#follows-summary');
  if (state.followsLoading) summary.textContent = '正在读取关注列表…';
  else if (data && state.followsLoaded) summary.textContent = `共 ${data.total} 位关注 · 直播中 ${data.live}${data.partial ? ' · 仅读取部分' : ''}`;
  else if (a.configured) summary.textContent = '点击「刷新关注」读取你关注的主播与开播状态。';
  else summary.textContent = '绑定并校验快手账号后，读取你关注的主播与开播状态。';
  const warning = data && (data.partial || data.warning) ? (data.warning || '关注数量较多，仅读取了部分关注。') : '';
  $('#follows-warning').hidden = !warning; $('#follows-warning').textContent = warning;
  const status = $('#follows-status');
  if (state.followsError) status.textContent = state.followsError;
  else if (!a.configured) status.textContent = '先在上方绑定自己的快手账号，再读取关注列表筛选监控对象。';
  else if (state.followsLoading) status.textContent = '正在从快手读取关注列表，请稍候…';
  else if (state.followsLoaded) status.textContent = '已读取关注列表；勾选候选主播后可以批量订阅，或直接订阅单一位。';
  else status.textContent = '点击「刷新关注」读取你关注的主播与开播状态。';
  renderFollowList();
}
function renderFollowList() {
  const list = $('#follow-list'); if (!list) return;
  list.replaceChildren();
  const a = accountInfo(), canWrite = writable(), session = followSession();
  const items = Array.isArray(state.follows?.items) ? state.follows.items : [];
  const visible = followItems();
  const valid = new Set(items.map(i => i.uid));
  state.selectedFollows = new Set([...state.selectedFollows].filter(uid => valid.has(uid)));
  if (!a.configured || state.followsLoading || !state.followsLoaded) { syncFollowControls(); return; }
  if (!visible.length) {
    const empty = node('div', undefined, 'empty-state');
    empty.append(icon('filter'), node('h2', items.length ? '没有符合条件的关注主播' : '关注列表为空'), node('p', items.length ? '试试其他筛选条件或搜索词。' : '当前快手账号没有关注任何主播，或关注列表暂不可见。'));
    list.append(empty); syncFollowControls(); return;
  }
  visible.forEach(item => {
    const row = node('article', undefined, 'follow-item'), check = node('input', undefined, 'follow-check');
    check.type = 'checkbox'; check.checked = state.selectedFollows.has(item.uid);
    const subscribed = (item.sessions || []).includes(session);
    check.disabled = !canWrite || !session || subscribed; check.setAttribute('aria-label', `选择 ${item.name}`);
    check.addEventListener('change', () => { if (check.checked) state.selectedFollows.add(item.uid); else state.selectedFollows.delete(item.uid); syncFollowControls(); });
    const copy = node('div', undefined, 'follow-copy'), titleRow = node('div', undefined, 'follow-title');
    titleRow.append(node('strong', item.name), node('span', item.live ? '直播中' : '未开播', `tag ${item.live ? 'tag-green' : ''}`), node('span', item.monitored ? '已监控' : '未监控', `tag ${item.monitored ? 'tag-green' : ''}`));
    copy.append(titleRow, node('small', item.uid, 'mono'));
    if (item.title) copy.append(node('p', item.title, 'muted'));
    const button = node('button', subscribed ? '已订阅' : '订阅', `button button-small ${subscribed ? 'button-quiet' : 'button-tonal'}`);
    button.type = 'button'; button.disabled = !canWrite || !session || subscribed;
    button.setAttribute('aria-label', `${subscribed ? '已订阅' : '订阅'} ${item.name}`);
    button.addEventListener('click', () => guardWrite(button, async () => {
      const result = await api('POST', 'subscribe', { target: item.uid, session });
      toast(result.unknown ? `已订阅 ${item.name}，当前状态未知，稍后自动重试。` : result.added ? `已订阅 ${item.name}，首次检测静默建立基线。` : `该会话已订阅 ${item.name}。`);
      await pullStatus(); await loadFollows(false);
    }));
    row.append(check, node('span', (item.name || '?').slice(0, 1), 'avatar'), copy, button); list.append(row);
  });
  syncFollowControls();
}
function syncFollowControls() {
  const session = followSession(), items = Array.isArray(state.follows?.items) ? state.follows.items : [], visible = followItems(), canWrite = writable();
  const selectable = visible.filter(item => !(item.sessions || []).includes(session)), selectableIds = new Set(selectable.map(i => i.uid));
  state.selectedFollows = new Set([...state.selectedFollows].filter(uid => selectableIds.has(uid)));
  const count = state.selectedFollows.size, selectAll = $('#follow-select-all');
  selectAll.checked = selectable.length > 0 && count === selectable.length;
  selectAll.indeterminate = count > 0 && count < selectable.length;
  selectAll.disabled = !canWrite || !selectable.length;
  const button = $('#follow-subscribe-selected'); button.textContent = `订阅所选 (${count})`;
  button.disabled = !canWrite || !count || !session;
}
async function loadFollows(force = false) {
  if (!state.data || state.followsLoading) return;
  const a = accountInfo();
  if (!a.configured) { state.follows = null; state.followsLoaded = false; state.followsError = ''; renderFollows(); return; }
  state.followsLoading = true; state.followsError = ''; renderFollows();
  try {
    const result = await api('POST', 'follows', { refresh: Boolean(force) });
    if (!Array.isArray(result.items)) throw new Error('关注列表数据格式异常，请稍后重试。');
    state.follows = result; state.followsLoaded = true;
  } catch (error) { state.followsError = error.message || '读取关注列表失败，请稍后重试。'; }
  finally { state.followsLoading = false; renderFollows(); }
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
  const pages = Object.keys(pageCopy), i = pages.indexOf(state.page), total = pages.length;
  const next = e.key === 'Home' ? 0 : e.key === 'End' ? total - 1 : (i + (e.key === 'ArrowRight' ? 1 : total - 1)) % total;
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
$('#account-change').addEventListener('click', () => { state.accountEditing = true; renderAccount(); $('#account-cookie').focus(); });
$('#account-form').addEventListener('submit', e => {
  e.preventDefault();
  if (!writable()) { toast('监控当前未运行，账号未提交。', true); return; }
  const input = $('#account-cookie'), cookie = input.value.trim(), error = $('#account-error');
  error.hidden = true;
  if (!cookie) { error.textContent = '请先粘贴快手网页 Cookie。'; error.hidden = false; return; }
  guardWrite($('#account-bind'), async () => {
    const result = await api('POST', 'account', { action: 'bind', cookie });
    input.value = ''; state.accountEditing = false; state.follows = null; state.followsLoaded = false; state.followsError = ''; state.selectedFollows = new Set();
    await pullStatus(); toast(`已绑定快手账号：${result.account.name || result.account.uid}，正在读取关注列表。`);
    await loadFollows(true);
  });
});
$('#account-refresh').addEventListener('click', () => guardWrite($('#account-refresh'), async () => {
  const result = await api('POST', 'account', { action: 'refresh' });
  await pullStatus(); toast(`账号校验通过：${result.account.name || result.account.uid}`); await loadFollows(true);
}));
$('#account-unbind').addEventListener('click', () => { if (!writable()) { toast('监控当前未运行或正在处理操作，请刷新后重试。', true); return; } $('#unbind-dialog').showModal(); });
$('#confirm-unbind').addEventListener('click', () => guardWrite($('#confirm-unbind'), async () => {
  await api('POST', 'account', { action: 'unbind' }); $('#unbind-dialog').close(); state.accountEditing = false;
  state.follows = null; state.followsLoaded = false; state.followsError = ''; state.selectedFollows = new Set();
  await pullStatus(); toast('已解除快手账号绑定并清除保存的 Cookie。');
}));
$('#follows-refresh').addEventListener('click', () => guardWrite($('#follows-refresh'), async () => { await loadFollows(true); }));
$('#follow-search').addEventListener('input', e => { state.followSearch = e.target.value; renderFollowList(); });
$$('[data-follow-filter]').forEach(b => b.addEventListener('click', () => { state.followFilter = b.dataset.followFilter; $$('[data-follow-filter]').forEach(el => el.setAttribute('aria-pressed', String(el === b))); renderFollowList(); }));
$('#follow-session').addEventListener('change', e => { state.followSession = e.target.value; renderFollows(); });
$('#follow-select-all').addEventListener('change', e => {
  const session = followSession(), selectable = followItems().filter(item => !(item.sessions || []).includes(session));
  if (e.target.checked) selectable.forEach(item => state.selectedFollows.add(item.uid)); else selectable.forEach(item => state.selectedFollows.delete(item.uid));
  renderFollowList();
});
$('#follow-subscribe-selected').addEventListener('click', () => {
  const session = followSession(), uids = [...state.selectedFollows], button = $('#follow-subscribe-selected');
  if (!writable() || !session || !uids.length) return;
  guardWrite(button, async () => {
    const result = await api('POST', 'subscribe_many', { uids, session });
    const added = result.added?.length || 0, existing = result.existing?.length || 0, unknown = result.unknown?.length || 0, errors = result.errors?.length || 0;
    state.selectedFollows = new Set();
    toast(`已订阅 ${added} 位主播${unknown ? `（${unknown} 位当前状态未知，稍后自动重试）` : ''}${existing ? `，${existing} 位已订阅` : ''}${errors ? `，${errors} 位未添加` : ''}。`, errors > 0);
    await pullStatus(); await loadFollows(false);
  });
});
window.addEventListener('beforeunload', e => { if (state.dirty) { e.preventDefault(); e.returnValue = ''; } });
matchMedia('(prefers-color-scheme:dark)').addEventListener('change', () => { if (state.theme === 'system') theme('system'); });

// 仅顶层本地开发预览可启用；合成数据不持久化，不发出网络请求。
let demoData;
const demoFollows = [
  { uid: 'demo_alice', name: '林间电台', live: true, title: '今晚一起听歌' },
  { uid: 'demo_bob', name: '小岛日常', live: false, title: '海岛生活记录' },
  { uid: 'demo_carol', name: '山顶放映厅', live: true, title: '周末电影夜' },
  { uid: 'demo_dave', name: '慢生活手作', live: false, title: '' },
];
function demoApi(method, endpoint, body) {
  if (!demoData) {
    const now = Date.now() / 1000, s = 'qq-bot:GroupMessage:100001';
    demoData = { running: true, paused: false, csrf: 'local-preview-only', version: '0.3.0', sessions: [s, 'qq-bot:FriendMessage:100002'], account: { configured: false, can_bind: true, uid: '', name: '', checked_at: 0 }, settings: { check_interval: 120, live_confirmations: 2, offline_confirmations: 3, max_channels: 30, notify_offline: true, admin_only: true, cookie_configured: false, can_save: true, revision: 'demo' }, channels: [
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
  if (endpoint === 'account') {
    if (body.action === 'bind') {
      if (!String(body.cookie || '').trim()) throw new Error('请先粘贴快手网页 Cookie。');
      demoData.account = { configured: true, can_bind: true, uid: 'demo_me', name: '演示账号', checked_at: Date.now() / 1000 };
      return { ok: true, account: structuredClone(demoData.account) };
    }
    if (body.action === 'unbind') { demoData.account = { configured: false, can_bind: true, uid: '', name: '', checked_at: 0 }; return { ok: true, account: structuredClone(demoData.account) }; }
    if (body.action === 'refresh') { if (!demoData.account.configured) throw new Error('尚未绑定快手账号。'); demoData.account.checked_at = Date.now() / 1000; return { ok: true, account: structuredClone(demoData.account) }; }
    throw new Error('不支持的演示操作');
  }
  if (endpoint === 'follows') {
    if (!demoData.account.configured) throw new Error('尚未绑定快手账号。');
    const items = demoFollows.map(item => { const c = demoData.channels.find(c => c.uid === item.uid); return { ...item, monitored: Boolean(c), sessions: c ? [...c.sessions] : [] }; });
    return { ok: true, items, total: items.length, live: items.filter(i => i.live).length, partial: false, warning: '', account: structuredClone(demoData.account) };
  }
  if (endpoint === 'subscribe_many') {
    const added = [], existing = [];
    for (const uid of body.uids || []) {
      let c = demoData.channels.find(c => c.uid === uid);
      if (c && c.sessions.includes(body.session)) { existing.push(uid); continue; }
      const info = demoFollows.find(i => i.uid === uid);
      if (!c) { c = { uid, name: info?.name || '新订阅示例', live: info?.live ?? null, unknown: !info, sessions: [], last_success: 0, failures: 0, pending: 0 }; demoData.channels.push(c); }
      c.sessions.push(body.session); added.push(uid);
    }
    return { ok: true, added, existing, unknown: [], errors: [] };
  }
  throw new Error('不支持的演示操作');
}
async function start() {
  theme('dark'); go(location.hash.slice(1));
  if (demo) $('#preview-banner').hidden = false;
  try { if (!demo) { if (!bridge) throw new Error('请从 AstrBot 后台的插件可视化视图打开此页面。'); await bridge.ready(); bridge.onContext?.(() => { if (state.theme === 'system') theme('system'); }); } await refresh();
    if (state.page === 'discover' && state.data?.running && !state.data.paused && accountInfo().configured && !state.followsLoaded && !state.followsLoading && !state.followsError) await loadFollows(false);
  }
  catch (error) { showError(error.message || '无法连接 AstrBot 后台。'); }
  setInterval(() => { if (!document.hidden && !state.busy && !$('#add-dialog').open && !$('#confirm-dialog').open && !$('#unbind-dialog').open) refresh(); }, 20000);
}
start();
