/* Phanthy 第六出口的主面板接线与账号区行为。
 *
 * 静态部分验证七处入口和默认关闭；行为部分按生产约定展开两份 wb-panel
 * 资产，在 VM 里跑真实 phanthy-accounts.js，getJSON/postJSON 全部是离线桩。
 * Run with Node: node tests/_test_phanthy_ui.js
 */
'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const {dashboardHtml, dashboardScript} = require('./_dashboard_source.js');

let checks = 0;
function check(ok, label) {
  assert.ok(ok, label);
  checks += 1;
}

const FRONTEND = path.resolve(__dirname, '..', 'frontend');
function panelAsset(name) {
  return fs.readFileSync(path.join(FRONTEND, 'web', name), 'utf8');
}
function expandPhanthyAssets(text) {
  return text.replace(/<!--wb-panel:(phanthy-accounts\.(?:css|js))-->/g, function(_, name) {
    return panelAsset(name);
  });
}
const rawHtml = dashboardHtml();
const html = expandPhanthyAssets(rawHtml);
const script = expandPhanthyAssets(dashboardScript());
const css = panelAsset('phanthy-accounts.css');
const js = panelAsset('phanthy-accounts.js');
function inlineBlock(text, tag, id) {
  const open = '<' + tag + ' id="' + id + '">\n';
  const start = text.indexOf(open);
  const end = text.indexOf('\n</' + tag + '>', start);
  return start < 0 || end < 0 ? '' : text.slice(start + open.length, end);
}
function blockFrom(text, marker, endMarker) {
  const start = text.indexOf(marker);
  if (start < 0) return '';
  const end = endMarker ? text.indexOf(endMarker, start) : text.length;
  return end < 0 ? text.slice(start) : text.slice(start, end);
}

// ---------------------------------------------------------------------------
// 资产与七处入口（默认关闭；启用后才出现）
// ---------------------------------------------------------------------------
check(rawHtml.includes('<style id="phanthy-accounts-css">\n<!--wb-panel:phanthy-accounts.css-->\n</style>'),
      'phanthy CSS must be a wb-panel marker in dashboard');
check(rawHtml.includes('<script id="phanthy-panel-js">\n<!--wb-panel:phanthy-accounts.js-->\n</script>'),
      'phanthy JS must be a wb-panel marker in dashboard');
check(html.includes('<style id="phanthy-accounts-css">\n') && inlineBlock(html, 'style', 'phanthy-accounts-css').includes('.phanthy-table'),
      'phanthy CSS expands into the styled dashboard');
check(html.includes('<script id="phanthy-panel-js">\n') && inlineBlock(html, 'script', 'phanthy-panel-js') === js,
      'phanthy JS expands into the scripted dashboard');
check(!rawHtml.includes('phanthyOpenBtn') && !rawHtml.includes('phanthyModal'),
      'old floating Phanthy panel is completely removed');
check(css.includes('.realm-badge-phanthy') && css.includes('.phanthy-authbox'),
      'Phanthy CSS carries badge and account OAuth layout');
check(css.includes('@media (min-width: 641px)') &&
      css.includes('#phanthyAccountsSection .phanthy-table col.pa-col-account') &&
      css.includes('#phanthyAccountsSection .phanthy-actions {') &&
      css.includes('flex-wrap: nowrap'),
      'Phanthy desktop account table carries compact column widths and nowrap actions');

const headerRealm = blockFrom(html, 'id="headerRealmMenu"', '</div>');
const headerView = blockFrom(html, 'id="headerViewMenu"', '</div>');
const nextRealm = blockFrom(html, 'id="nextRealmMenu"', '</div>');
check(headerRealm.includes('data-realm="phanthy"') && headerRealm.includes('<span>Phanthy</span>'),
      'legacy gateway realm menu includes hidden Phanthy choice');
check(headerView.includes('data-realm="phanthy"') && headerView.includes('<span>Phanthy</span>'),
      'legacy view realm menu includes hidden Phanthy choice');
check(nextRealm.includes('data-realm="phanthy"') && nextRealm.includes('<span>Phanthy</span>'),
      'next top-bar view menu includes hidden Phanthy choice');
check((html.match(/data-realm="phanthy"/g) || []).length === 6,
      'both legacy menus, next picker, two next switches and analytics carry Phanthy');
check(html.includes('id="nextGatewayRealmPhanthy"') && html.includes('id="nextAccountsRealmPhanthy"'),
      'next gateway/account view buttons include Phanthy');
check(blockFrom(html, 'id="gatewayRealmButtons"', '</div>').includes('data-gateway-opt="phanthy"'),
      'gateway default-exit buttons include Phanthy');
check(blockFrom(html, 'id="analyticsRealmSeg"', '</div>').includes('data-realm="phanthy"'),
      'analytics realm segmented control includes Phanthy');
check(html.includes('id="tabPhanthy"') && html.includes('onclick="switchViewRealm(\'phanthy\')"') &&
      html.includes('id="tabPhanthyDefaultBadge"') && html.includes('id="tabPhanthyViewBadge"'),
      'overview has a Phanthy realm card with active/default badges');
check(html.includes('id="phanthyAccountsSection"') && html.includes('id="phanthyAccountsBody"') &&
      html.includes('id="phanthySearchFilter"') && html.includes('id="phanthyStatusFilter"'),
      'accounts page has the Phanthy section, search and status filter');
check(html.includes('id="btnPhanthyOAuth"') && html.includes('id="phanthyOAuthLink"') &&
      html.includes('id="phanthyOAuthCallback"') && html.includes('id="btnPhanthyOAuthComplete"') &&
      html.includes('id="phanthyImportJson"') && html.includes('id="btnPhanthyImportSubmit"'),
      'Phanthy accounts section owns OAuth link, full callback paste and credential import');
check(html.includes('id="choosePhanthyCols"') && html.includes('id="phanthyColBox"') &&
      js.includes('class="phanthy-select"') && js.includes('id="phanthySelAll"'),
      'Phanthy account list exposes show-column controls and multiple selection');
check(html.includes('id="btnPhanthyCheckin"') && html.includes('id="btnPhanthyCredits"') &&
      html.includes('id="btnPhanthyTest"') && html.includes('id="btnPhanthyKeepalive"') &&
      html.includes('id="btnPhanthyBulkEnable"') && html.includes('id="btnPhanthyBulkDisable"') &&
      html.includes('id="btnPhanthyBulkDelete"'),
      'Phanthy account toolbar covers batch checkin/credits/test/keepalive/enable/disable/delete');

const settingKeyAt = html.indexOf('data-setting-keywords="phanthy');
const settingStart = html.lastIndexOf('<section', settingKeyAt);
const settingEnd = html.indexOf('</section>', settingKeyAt);
const settingHtml = settingKeyAt >= 0 ? html.slice(settingStart, settingEnd) : '';
check(settingHtml.includes('data-settings-group="api"') && settingHtml.includes('id="setPhanthyEnabled"') &&
      settingHtml.includes('id="setPhanthyAutoClaim"') && settingHtml.includes('id="setPhanthyAutoRefresh"') &&
      settingHtml.includes('id="setPhanthyMaxConcurrent"') && settingHtml.includes('id="setPhanthyTimeout"') &&
      settingHtml.includes('id="setPhanthyStreamTimeout"') && settingHtml.includes('id="setPhanthyHint"'),
      'settings/api contains the Phanthy switch, auto-claim/refresh, concurrency and timeouts');
check(!/<input id="setPhanthyEnabled"[^>]*\bchecked\b/.test(settingHtml),
      'Phanthy switch defaults to off');
check(html.includes('id="setPhanthyEnabled"') && !html.includes('id="phanthyEnabledToggle"'),
      'settings section is the single enable-switch entry');
check(blockFrom(html, 'id="unifiedModelsTable"', '</table>').includes('um-phanthy-col') &&
      script.includes("inp('um-phanthy',ph") && script.includes("['.um-phanthy','phanthy']"),
      'unified backup model table has Phanthy column, row builder and save mapping');
check(script.includes('/phanthy/overview') && script.includes('/phanthy/oauth/start') &&
      script.includes('/phanthy/oauth/complete') && script.includes('/phanthy/accounts/import') &&
      script.includes('/phanthy/credits/refresh') && script.includes('/phanthy/accounts/checkin') &&
      script.includes('/phanthy/keepalive'),
      'Phanthy dashboard code calls the complete admin API set');
check(js.includes('window.PhanthyAccounts = {') && !/sk-[A-Za-z0-9]{20,}/.test(js) &&
      !/refresh_token\s*[:=]\s*["'][A-Za-z0-9]/.test(js),
      'Phanthy module only exposes a narrow API and ships no credentials');
const switchViewBlock = blockFrom(script, 'async function switchViewRealm(r){', 'async function setAnalyticsRealm');
check(script.includes('const isPhanthyView = (window.VIEW_REALM === "phanthy");') &&
      script.includes('const isAnyExternalView = isExternalView || isPhanthyView;') &&
      switchViewBlock.includes('if(r === "phanthy"){') &&
      switchViewBlock.includes('window.PhanthyAccounts.ensureLoaded(true)'),
      'overview view flags and switchViewRealm route Phanthy through its own module');
check(script.includes("viewFromUrl === 'phanthy'") &&
      script.includes("if(window.VIEW_REALM === 'phanthy') window.PhanthyAccounts.ensureLoaded(true);"),
      '?view=phanthy is accepted and boots its overview');
check(script.includes("['all', 'cn', 'intl', 'codearts', 'raccoon', 'quwork', 'phanthy'].indexOf(realm)") &&
      blockFrom(script, 'function syncAnalyticsRealmButtons(){', 'async function setAnalyticsRealm').includes("'phanthy'"),
      'analytics whitelist and realm button sync accept Phanthy');
check((script.match(/opts\.includes\('phanthy'\).*window\.PhanthyAccounts\.refresh\(\)/g) || []).length >= 2,
      'Phanthy overview has the same 30-second and visibility refresh hooks as QuWork');
check(script.includes('realmShortLabel(acc.realm)') && html.includes('#pageAnalytics .realm-phanthy'),
      'usage-by-account badge derives its label from REALM_META instead of forcing cn');

// ---------------------------------------------------------------------------
// REALM_META / REALM_ORDER 与实际导出：由同一份代码执行，非只搜文案。
// ---------------------------------------------------------------------------
const metaStart = script.indexOf('const REALM_META = {');
const metaEndMarker = "REALM_ORDER.push('phanthy');";
const metaEnd = script.indexOf(metaEndMarker, metaStart) + metaEndMarker.length;
check(metaStart >= 0 && metaEnd > metaStart, 'runtime REALM_META plus Phanthy append is discoverable');
const realmWindow = {REALM_OPTIONS: ['intl', 'cn']};
const realmApi = new Function('window', script.slice(metaStart, metaEnd) + '\nreturn {'
  + 'REALM_META, REALM_ORDER, realmMeta, realmEnabled, realmShortLabel, realmKeyLabel,'
  + 'realmBadgeClass, realmKeyChoices, realmLabelsMap};')(realmWindow);
check(realmApi.REALM_META.phanthy && realmApi.REALM_META.phanthy.label === 'Phanthy' &&
      realmApi.REALM_ORDER.join(',') === 'intl,cn,codearts,raccoon,quwork,phanthy',
      'REALM_META registers Phanthy and REALM_ORDER derives its last place');
check(realmApi.realmKeyLabel('phanthy') === '固定 Phanthy 出口' &&
      realmApi.realmBadgeClass('phanthy') === 'realm-badge-phanthy' &&
      realmApi.realmLabelsMap().phanthy === 'Phanthy',
      'realm label, key label and badge class derive from REALM_META');
check(!realmApi.realmKeyChoices('').some(function(c) { return c[0] === 'phanthy'; }),
      'new API key select hides disabled Phanthy');
check(realmApi.realmKeyChoices('phanthy').some(function(c) {
  return c[0] === 'phanthy' && c[1] === '固定 Phanthy 出口';
}), 'already-bound API key keeps its Phanthy choice while disabled');
realmWindow.REALM_OPTIONS = ['intl', 'cn', 'phanthy'];
check(realmApi.realmKeyChoices('').map(function(c) { return c[0]; }).join(',') === ',intl,cn,phanthy',
      'enabled Phanthy appears in the API key fixed-exit select');

// 统一模型表列显隐：真执行两个可见性切换。
const visStart = script.indexOf('function unifiedQuworkAvailable(){');
const visEnd = script.indexOf('function _umRowHtml(', visStart);
const qwCol = {style:{display:'none'}}, phCol = {style:{display:'none'}};
const visDocument = {querySelectorAll: function(sel) {
  if(sel.indexOf('um-quwork-col') >= 0) return [qwCol];
  if(sel.indexOf('um-phanthy-col') >= 0) return [phCol];
  return [];
}};
const visWindow = {REALM_OPTIONS: ['intl', 'cn']};
const applyVisibility = new Function('window', 'document',
  script.slice(visStart, visEnd) + '\nreturn applyUnifiedQuworkVisibility;')(visWindow, visDocument);
applyVisibility();
check(qwCol.style.display === 'none' && phCol.style.display === 'none',
      'unified model table hides both optional realm columns while disabled');
visWindow.REALM_OPTIONS = ['intl', 'cn', 'quwork', 'phanthy'];
applyVisibility();
check(qwCol.style.display === '' && phCol.style.display === '',
      'unified model table reveals Phanthy column when enabled');

// 出口下拉的实际选项已经在上方 realmApi 执行验证；设置区回填/保存走真实模块。
function makeNode(id) {
  const attrs = {};
  const classes = new Set();
  const node = {
    id: id || '', style: {}, hidden: false, checked: false, disabled: false,
    value: '', textContent: '', innerHTML: '', className: '', href: '', dataset: {},
    defaultChecked: false, indeterminate: false, onclick: null,
    classList: {
      add: function(c) { classes.add(c); },
      remove: function(c) { classes.delete(c); },
      contains: function(c) { return classes.has(c); },
      toggle: function(c, force) {
        if(force === undefined) { if(classes.has(c)) classes.delete(c); else classes.add(c); }
        else if(force) classes.add(c); else classes.delete(c);
        return classes.has(c);
      }
    },
    setAttribute: function(k, v) { attrs[String(k)] = String(v); },
    getAttribute: function(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    removeAttribute: function(k) { delete attrs[String(k)]; },
    addEventListener: function() {}, appendChild: function() {},
    querySelector: function() { return null; },
    querySelectorAll: function() { return []; },
    closest: function() { return null; },
    focus: function() {}
  };
  return node;
}

function harness(overrides) {
  overrides = overrides || {};
  const nodes = new Map();
  const calls = [];
  const store = {};
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, makeNode(id));
    return nodes.get(id);
  }
  const settings = Object.assign({
    enabled: true, credits_auto_claim: false, credits_auto_refresh: true,
    max_concurrent: 4, timeout_seconds: 25, stream_timeout_seconds: 500
  }, overrides.settings || {});
  const overview = Object.assign({
    configured: true, enabled: true, count: 3,
    stats: {total: 3, healthy: 2, enabled: 2},
    accounts: [
      {uid: 'ph-1', name: 'Alice', email: 'alice@example.invalid', credits: 42.5,
        disabled: false, healthy: true, last_error: '', group: 'red', note: 'primary',
        checkin: {status: 'claimed', day: '2026-12-23', credit: 3}},
      {uid: 'ph-2', name: 'Bob', email: '', credits: 7,
        disabled: true, healthy: false, last_error: 'disabled by panel', group: 'blue', note: ''},
      {uid: 'ph-3', name: 'Cara', credits: 10.25,
        disabled: false, healthy: true, last_error: '', group: 'red', note: ''}
    ]
  }, overrides.overview || {});
  const document = {
    readyState: 'complete', body: makeNode('body'),
    getElementById: node,
    querySelectorAll: function(sel) {
      if (sel === '[data-phanthy-col]') {
        const col = node('col-note');
        col.setAttribute('data-phanthy-col', 'note');
        return [col];
      }
      return [];
    },
    createElement: function(tag) { return makeNode('created-' + tag); },
    addEventListener: function() {}
  };
  const win = {
    document: document, console: console,
    REALM_OPTIONS: (settings.enabled ? ['intl', 'cn', 'phanthy'] : ['intl', 'cn']),
    localStorage: {
      getItem: function(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
      setItem: function(k, v) { store[k] = String(v); }
    },
    sessionStorage: {getItem: function() { return ''; }, setItem: function() {}},
    fetch: function() { return Promise.reject(new Error('fetch must not run while JSON helpers exist')); },
    confirm: function() { return true; },
    toast: function() {}
  };
  win.window = win;
  win.getJSON = async function(url) {
    calls.push({method: 'GET', url: url});
    if (url === '/settings') return {phanthy: Object.assign({}, settings)};
    if (url === '/phanthy/overview') return JSON.parse(JSON.stringify(overview));
    throw new Error('unexpected GET ' + url);
  };
  win.postJSON = async function(url, body) {
    const plain = body && typeof body === 'object' ? JSON.parse(JSON.stringify(body)) : body;
    calls.push({method: 'POST', url: url, body: plain});
    if (url === '/settings/save') {
      if (plain && plain.phanthy) Object.assign(settings, plain.phanthy);
      return {ok: true};
    }
    if (url === '/phanthy/oauth/start') {
      return {ok: true, login_id: 'login-1', url: 'https://code.phanthy.com/oauth/authorize?state=s1'};
    }
    if (url === '/phanthy/oauth/complete') return {ok: true, uid: 'ph-new', account: 'New account'};
    if (url === '/phanthy/test') return {ok: true, accounts: overview.accounts.length};
    if (url === '/phanthy/keepalive') return {ok: true};
    if (url === '/phanthy/credits/refresh' || url === '/phanthy/accounts/checkin') {
      return {ok: true, results: (plain.uids || []).map(function(uid) { return {uid: uid, ok: true}; })};
    }
    if (url === '/phanthy/accounts/delete') {
      const uid = String((plain && plain.uid) || '');
      overview.accounts = overview.accounts.filter(function(a) { return String(a.uid) !== uid; });
      return {ok: true};
    }
    if (url.indexOf('/phanthy/accounts/') === 0) return {ok: true};
    return {ok: true};
  };
  win.refreshActiveRealm = async function() {
    calls.push({method: 'INVOKE', url: 'refreshActiveRealm'});
    win.REALM_OPTIONS = settings.enabled ? ['intl', 'cn', 'phanthy'] : ['intl', 'cn'];
  };
  win.updateUI = function() { calls.push({method: 'INVOKE', url: 'updateUI'}); };
  win.nextSyncChrome = function() { calls.push({method: 'INVOKE', url: 'nextSyncChrome'}); };
  const context = vm.createContext(Object.assign(win, {console: console, setTimeout: setTimeout, clearTimeout: clearTimeout}));
  vm.runInContext(js, context, {filename: 'phanthy-accounts.js'});
  return {win: win, node: node, calls: calls, settings: settings, overview: overview, context: context};
}
function posts(calls, url) {
  return calls.filter(function(c) { return c.method === 'POST' && c.url === url; });
}

// ---------------------------------------------------------------------------
// 真实模块行为：设置回填/保存、总览加载、筛选/列/多选、OAuth、导入和批量逐项反馈
// ---------------------------------------------------------------------------
(async function() {
  const h = harness();
  const win = h.win;
  const node = h.node;
  const PA = win.PhanthyAccounts;
  check(PA && typeof PA.refresh === 'function' && typeof PA.ensureLoaded === 'function' &&
        typeof PA.overview === 'function' && typeof PA.accounts === 'function',
        'window.PhanthyAccounts exposes the narrow overview/account API');
  check(!('QuWorkAccounts' in win) && !('togglePhanthy' in win),
        'Phanthy module does not leak QuWork or broad globals');

  await PA.loadSettingsState();
  check(node('setPhanthyEnabled').checked === true &&
        node('setPhanthyAutoClaim').checked === false &&
        node('setPhanthyAutoRefresh').checked === true &&
        node('setPhanthyMaxConcurrent').value === 4 &&
        node('setPhanthyTimeout').value === 25 &&
        node('setPhanthyStreamTimeout').value === 500,
        'loadSettingsState backfills every Phanthy setting from /settings');
  check(node('setPhanthyState').textContent.indexOf('已启用') >= 0,
        'settings state label reflects enabled=true');

  const ov = await PA.refresh();
  check(PA.state.loaded === true && ov && ov.enabled === true && PA.state.overview.accounts[0].credits === 42.5,
        'refresh loads /phanthy/overview and preserves numeric points');
  check(PA.accounts().length === 3 && PA.healthy(PA.accounts()[0]) === true &&
        PA.healthy(PA.accounts()[1]) === false,
        'accounts()/healthy() follow Phanthy disabled and healthy flags');
  check(node('phanthyAccounts').innerHTML.includes('Alice') &&
        node('phanthyAccounts').innerHTML.includes('42.5') &&
        node('phanthyAccounts').innerHTML.includes('今日已签 +3'),
        'account table renders numeric balance, status and check-in outcome');
  check(node('phanthyAccounts').innerHTML.includes('col class="pa-col-account"') &&
        node('phanthyAccounts').innerHTML.includes('col class="pa-col-actions"') &&
        !node('phanthyAccounts').innerHTML.includes('<col style="width:300px">'),
        'account table renders named compact columns instead of fixed inline widths');
  check(node('phanthyAccounts').innerHTML.split('alice@example.invalid').length - 1 === 1,
        'account table shows a distinct email once');
  PA.state.overview.accounts.push({uid: 'ph-email', name: 'same@example.invalid',
    email: 'same@example.invalid', credits: 1, disabled: false, healthy: true, last_error: ''});
  PA._render();
  check(node('phanthyAccounts').innerHTML.split('same@example.invalid').length - 1 === 1,
        'account table suppresses the duplicate email line when name equals email');
  PA.state.overview.accounts.pop();
  PA._render();
  check(node('phanthyAcctCount').textContent.includes('共 3 个') &&
        node('phanthyFilterCount').textContent.includes('显示 3 / 3 个账号'),
        'account counts describe the loaded pool');

  PA.filterChange('query', 'bob');
  check(node('phanthyAccounts').innerHTML.includes('Bob') &&
        !node('phanthyAccounts').innerHTML.includes('Alice') &&
        node('phanthyFilterCount').textContent.includes('显示 1 / 3'),
        'search filters Phanthy accounts by name/remark/UID');
  PA.clearFilters();
  PA.filterChange('status', 'disabled');
  check(node('phanthyAccounts').innerHTML.includes('Bob') &&
        !node('phanthyAccounts').innerHTML.includes('Cara') &&
        node('phanthyFilterCount').textContent.includes('显示 1 / 3'),
        'status filter narrows to disabled accounts');
  PA.clearFilters();

  node('phanthyColBox').hidden = true;
  PA.toggleColBox();
  check(node('phanthyColBox').hidden === false && node('choosePhanthyCols').getAttribute('aria-expanded') === 'true',
        'display-columns control opens its checkbox box');
  const col = node('col-note');
  col.checked = false;
  PA.setCol(col);
  check(node('phanthyAccounts').innerHTML.includes('phanthy-hide-note') &&
        h.win.localStorage.getItem('wb.phanthy.cols').includes('"note":false'),
        'hiding a column re-renders the table and persists the choice');
  col.checked = true;
  PA.setCol(col);
  PA.toggleColBox();

  const sel = makeNode('checkbox');
  sel.checked = true;
  sel.setAttribute('data-uid', 'ph-1');
  PA.toggleSelection(sel);
  check(node('phanthyFilterCount').textContent.includes('已选 1'),
        'multi-select updates the selected count');
  await PA.checkinAll(node('btnPhanthyCheckin'));
  let p = posts(h.calls, '/phanthy/accounts/checkin');
  check(p.length === 1 && JSON.stringify(p[p.length - 1].body.uids) === JSON.stringify(['ph-1']) &&
        node('phanthyActionSummary').textContent.includes('成功 1/1'),
        'batch check-in honors checked rows and reports item results');
  sel.checked = false;
  PA.toggleSelection(sel);
  await PA.refreshCredits(node('btnPhanthyCredits'));
  p = posts(h.calls, '/phanthy/credits/refresh');
  check(p.length === 1 && JSON.stringify(p[p.length - 1].body.uids) === JSON.stringify(['ph-1', 'ph-3']) &&
        node('phanthyActionSummary').textContent.includes('成功 2/2'),
        'refresh balance falls back to all enabled rows and reports item results');
  await PA.testAll(node('btnPhanthyTest'));
  const tests = posts(h.calls, '/phanthy/accounts/test');
  check(tests.length === 2 && tests[0].body.uid === 'ph-1' && tests[1].body.uid === 'ph-3' &&
        node('phanthyActionSummary').textContent.includes('成功 2/2'),
        'single-row tests are called per enabled account with batch feedback');
  await PA.accountAction('test', 'ph-1');
  check(posts(h.calls, '/phanthy/accounts/test').length === 3,
        'single-row test reaches the Phanthy account test endpoint');

  await PA.startOAuth(node('btnPhanthyOAuth'));
  check(PA.state.login && PA.state.login.login_id === 'login-1' &&
        node('phanthyOAuthLink').hidden === false &&
        node('phanthyOAuthLink').href.indexOf('https://code.phanthy.com/oauth/') === 0,
        'OAuth start exposes the generated link and remembers login_id');
  node('phanthyOAuthCallback').value = 'https://code.phanthy.com/callback?code=abc&state=s1';
  await PA.completeOAuth(node('btnPhanthyOAuthComplete'));
  p = posts(h.calls, '/phanthy/oauth/complete');
  check(p.length === 1 && p[0].body.login_id === 'login-1' &&
        p[0].body.callback === 'https://code.phanthy.com/callback?code=abc&state=s1' &&
        PA.state.login === null && node('phanthyOAuthCallback').value === '',
        'OAuth completion sends login_id plus the complete pasted callback URL');

  node('phanthyImportJson').value = '{"refresh_token":"fixture-only-not-a-real-token"}';
  await PA.importJson(node('btnPhanthyImportSubmit'));
  p = posts(h.calls, '/phanthy/accounts/import');
  check(p.length === 1 && p[0].body.refresh_token === 'fixture-only-not-a-real-token' &&
        node('phanthyImportJson').value === '',
        'credential JSON import is posted to Phanthy and the textarea is cleared');
  check(h.calls.some(function(c) { return c.method === 'GET' && c.url === '/phanthy/overview'; }),
        'actions reload the real Phanthy overview endpoint');

  node('setPhanthyEnabled').checked = false;
  node('setPhanthyAutoClaim').checked = true;
  node('setPhanthyAutoRefresh').checked = false;
  node('setPhanthyMaxConcurrent').value = '5';
  node('setPhanthyTimeout').value = '31';
  node('setPhanthyStreamTimeout').value = '601';
  await PA.saveSettings(node('btnPhanthySaveSettings'));
  p = posts(h.calls, '/settings/save');
  const saved = p[p.length - 1].body.phanthy;
  check(p.length === 1 && saved.enabled === false && saved.credits_auto_claim === true &&
        saved.credits_auto_refresh === false && saved.max_concurrent === 5 &&
        saved.timeout_seconds === 31 && saved.stream_timeout_seconds === 601,
        'saveSettings maps all Phanthy fields to settings.phanthy');
  check(h.calls.filter(function(c) { return c.method === 'INVOKE' && c.url === 'refreshActiveRealm'; }).length === 1 &&
        h.calls.some(function(c) { return c.method === 'INVOKE' && c.url === 'updateUI'; }) &&
        h.calls.some(function(c) { return c.method === 'INVOKE' && c.url === 'nextSyncChrome'; }) &&
        win.REALM_OPTIONS.join(',') === 'intl,cn',
        'saving the switch refreshes realm options and hides the Phanthy entries');
  check(node('setPhanthyEnabled').checked === false && node('setPhanthyState').textContent.indexOf('默认关闭') >= 0,
        'saved disabled state reloads and displays consistently');

  node('setPhanthyEnabled').checked = true;
  await PA.saveSettings(node('btnPhanthySaveSettings'));
  check(win.REALM_OPTIONS.join(',') === 'intl,cn,phanthy' &&
        node('setPhanthyState').textContent.indexOf('已启用') >= 0,
        'saving enabled brings back Phanthy menu options via refreshActiveRealm');

  await PA.testConnection(node('btnPhanthyTestConn'));
  check(posts(h.calls, '/phanthy/test').length === 1 &&
        node('setPhanthyHint').textContent.includes('连接正常'),
        'settings test connection calls /phanthy/test');

  await PA.setAll(false, node('btnPhanthyBulkDisable'));
  const dis = posts(h.calls, '/phanthy/accounts/disable');
  check(dis.length === 3 && node('phanthyActionSummary').textContent.includes('成功 3/3'),
        'bulk disable runs per account and reports a complete success ratio');
  await PA.deleteSelected(node('btnPhanthyBulkDelete'));
  check(posts(h.calls, '/phanthy/accounts/delete').length === 3 &&
        PA.accounts().length === 0,
        'bulk delete removes every enabled-or-filtered target after confirmation');
  check(node('phanthyAccounts').innerHTML.includes('暂无 Phanthy 账号'),
        'empty account pool shows the OAuth/import guidance');

  // 最后一个场景专验 both bound 和 enabled 两种 Key 下拉场景已在上方执行 realmKeyChoices。
  console.log('phanthy dashboard UI assertions passed (' + checks + ' checks)');
})().catch(function(err) {
  console.error(err && err.stack || err);
  process.exitCode = 1;
});
