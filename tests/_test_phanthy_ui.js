/* Phanthy 第六出口的看板接线契约：独立资产占位、浮层入口、OAuth 回跳粘贴与账号面板。
 * Run with Node: node tests/_test_phanthy_ui.js
 */
'use strict';

const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const {dashboardHtml} = require('./_dashboard_source.js');

let checks = 0;
function check(ok, label) {
  assert.ok(ok, label);
  checks += 1;
}

const rawHtml = dashboardHtml();
function inlineBlock(tag, id) {
  const open = '<' + tag + ' id="' + id + '">\n';
  const start = rawHtml.indexOf(open);
  const end = rawHtml.indexOf('\n</' + tag + '>', start);
  return start < 0 || end < 0 ? '' : rawHtml.slice(start + open.length, end);
}
const css = inlineBlock('style', 'phanthy-accounts-css');
const js = inlineBlock('script', 'phanthy-panel-js');
const html = rawHtml;

check(css.includes('#phanthyOpenBtn{'), 'phanthy CSS is inline in dashboard');
check(js.includes('window.PhanthyAccounts = {'), 'phanthy JS is inline in dashboard');
check(!rawHtml.includes('<!--wb-panel:phanthy-accounts.'),
      'phanthy uses inline assets without adding frontend/web files');
check(rawHtml.includes('"Phanthy 接入": "Phanthy access"') &&
      rawHtml.includes('"Phanthy 接入": "Phanthy 接入"') &&
      rawHtml.includes('"启用 Phanthy 出口": "啟用 Phanthy 出口"'),
      'phanthy labels have matching English and Traditional Chinese dictionary entries');

check(js.includes('/phanthy/overview') && js.includes('/phanthy/oauth/start') &&
      js.includes('/phanthy/oauth/complete') && js.includes('/phanthy/accounts/import') &&
      js.includes('/phanthy/credits/refresh') && js.includes('/phanthy/accounts/checkin'),
      'panel calls all phanthy admin endpoints');
check(js.includes('callback:cb') || js.includes('callback: cb') || js.includes('{login_id:state.login.login_id, callback:cb}'),
      'OAuth completion sends pasted callback URL and login_id');
check(js.includes('accountAction') && js.includes('/phanthy/accounts/'), 'account controls target phanthy API');
check(js.includes('phanthyEnabled') && js.includes('/settings/save'), 'panel has enable switch through settings');
check(js.includes('setRealm') && js.includes('{realm:"phanthy"}'), 'panel can set phanthy as default exit');
check(!/sk-[A-Za-z0-9]{20,}/.test(js) && !/refresh_token\s*[:=]\s*["'][A-Za-z0-9]/.test(js),
      'panel source contains no real credentials');

// 用最小 DOM stub 真执行一次 init / refresh，确认全局 API 存在且未泄漏旧全局。
function fakeEl(id) {
  return {
    id: id || '', tagName: 'DIV', style: {}, hidden: false, value: '', checked: false,
    textContent: '', innerHTML: '', className: '', onclick: null, title: '',
    appendChild: function() {}, addEventListener: function() {},
    querySelector: function() { return fakeEl('q'); },
    querySelectorAll: function() { return []; },
    setAttribute: function() {}, getAttribute: function() { return ''; },
    classList: {toggle: function() {}, add: function() {}},
    focus: function() {}, remove: function() {}
  };
}
const nodes = {};
['phanthyReload', 'phanthySaveEnabled', 'phanthySetRealm', 'phanthyOAuthStart',
 'phanthyOAuthComplete', 'phanthyImportBtn', 'phanthyRefreshCredits', 'phanthyCheckin',
 'phanthyEnabled', 'phanthyAccounts', 'phanthyNote', 'phanthyOAuthLink',
 'phanthyOAuthBox', 'phanthyOAuthCallback', 'phanthyImportJson'].forEach(function(id) {
  nodes[id] = fakeEl(id);
});
const document = {
  readyState: 'complete', body: fakeEl('body'),
  createElement: function(tag) { const e = fakeEl(''); e.tagName = tag.toUpperCase(); return e; },
  getElementById: function(id) { return nodes[id] || null; },
  addEventListener: function() {}
};
document.body.appendChild = function(el) { if (el && el.id) nodes[el.id] = el; return el; };
const posts = [];
const win = {
  document: document, toast: function() {}, Promise: Promise, console: console,
  getJSON: function() { return Promise.resolve({enabled: true, accounts: [
    {uid: 'phanthy-account-1', name: 'Tester', credits: 42.5, healthy: true}
  ]}); },
  postJSON: function(url, body) { posts.push([url, body]); return Promise.resolve({ok: true}); }
};
win.window = win;
const context = vm.createContext(Object.assign(win, {
  document: document, fetch: function() { return Promise.reject(new Error('unused')); },
  sessionStorage: {getItem: function() { return ''; }}, localStorage: {getItem: function() { return ''; }}
}));
vm.runInContext(js, context, {filename: 'phanthy-accounts.js'});
check(win.PhanthyAccounts && typeof win.PhanthyAccounts.refresh === 'function' &&
      typeof win.PhanthyAccounts.ensureLoaded === 'function',
      'window.PhanthyAccounts exposed after module init');
check(!('QuWorkAccounts' in win), 'phanthy module does not leak QuWork globals');

(async function() {
  const ov = await win.PhanthyAccounts.refresh();
  check(win.PhanthyAccounts.state.loaded === true && ov.enabled === true,
        'refresh loads overview and stores enabled state');
  check(win.PhanthyAccounts.state.overview.accounts[0].credits === 42.5,
        'overview credits stay numeric points');
  await win.PhanthyAccounts.open();
  check(nodes.phanthyModal && nodes.phanthyModal.hidden === false,
        'open() shows the phanthy panel');
  nodes.phanthyEnabled.checked = true;
  await nodes.phanthySaveEnabled.onclick();
  check(posts.some(function(p) {
    return p[0] === '/settings/save' && p[1] && p[1].phanthy && p[1].phanthy.enabled === true;
  }), 'saving the enable checkbox posts settings/save phanthy.enabled');
  win.PhanthyAccounts.close();
  check(nodes.phanthyModal.hidden === true, 'close() hides the phanthy panel');
  console.log('phanthy dashboard UI assertions passed (' + checks + ' checks)');
})().catch(function(err) {
  console.error(err && err.stack || err);
  process.exitCode = 1;
});
