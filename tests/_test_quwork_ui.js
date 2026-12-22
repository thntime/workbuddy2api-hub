/* QuWork 第五出口在看板上的接线契约：设置开关、视图入口、账号区与三语文案。
 * Run with Node: node tests/_test_quwork_ui.js
 */
'use strict';

const assert = require('assert');
const {dashboardHtml, dashboardScript} = require('./_dashboard_source.js');

const html = dashboardHtml();
const script = dashboardScript();
let checks = 0;

function check(ok, label) {
  assert.ok(ok, label);
  checks += 1;
}

check(html.includes('id="quworkAccountsSection"'), 'quwork accounts section exists');
check(html.includes('id="setQuworkEnabled"'), 'quwork settings switch exists');
check(/id="setQuworkEnabled"[^>]*>/.test(html) && !/id="setQuworkEnabled"[^>]*checked/.test(html),
      'quwork settings switch defaults to off');
check((html.match(/data-realm="quwork"/g) || []).length >= 2, 'quwork is in both view menus');
check(html.includes('data-gateway-opt="quwork"'), 'quwork is in the gateway exit buttons');
check(html.includes('data-setting-keywords="quwork qurwork QuWork 网页积分"'), 'settings search keywords');

['setQuworkAutoClaim', 'setQuworkMaxConcurrent', 'setQuworkTimeout',
 'setQuworkStreamTimeout', 'setQuworkHint', 'quworkEnabledToggle',
 'quworkImportInput', 'quworkAccounts', 'quworkAcctCount'].forEach(function(id) {
  check(html.includes('id="' + id + '"'), 'missing UI id ' + id);
});

['/quwork/overview', '/quwork/accounts/import', '/quwork/accounts/enable',
 '/quwork/accounts/disable', '/quwork/accounts/credits', '/quwork/accounts/checkin',
 '/quwork/credits/refresh', '/quwork/test'].forEach(function(url) {
  check(script.includes(url), 'missing dashboard call ' + url);
});

['loadQuworkOverview', 'quworkImport', 'quworkSetEnabled', 'saveQuworkSettings',
 'testQuworkConnection', 'refreshQuworkCredits', 'quworkCheckinAll'].forEach(function(name) {
  check(script.includes('window.' + name + ' ='), 'missing dashboard function ' + name);
});

check(script.includes('const isQuworkView = (window.VIEW_REALM === "quwork");'), 'quwork view flag');
check(script.includes('isExternalView = isCodeartsView || isRaccoonView || isQuworkView;'),
      'quwork counts as external view');
check(script.includes('r === "quwork" ? "QuWork"'), 'realmLabel knows quwork');
check(script.includes("r === \"quwork\"") && script.includes('loadQuworkOverview(true)'),
      'switchViewRealm routes quwork');
check(html.includes('"Enable the QuWork exit"'), 'English dictionary has quwork switch');
check(html.includes('"啟用 QuWork 出口"'), 'Traditional Chinese dictionary has quwork switch');
check(script.includes("'quwork'"), 'quwork literal present in script');
check(html.includes('QuWork 账号'), 'accounts panel title');
check(html.includes('quwork-chat-auth'), 'import placeholder explains the web login JSON');

// The tiny state helper is extracted from the shipped script and run for real.
const block = html.match(/<script id="quwork-panel-js">([\s\S]*?)<\/script>/);
check(Boolean(block), 'quwork panel script block exists');
const fakeWindow = {};
const fakeDocument = {readyState: 'loading', addEventListener() {}, getElementById() { return null; }};
new Function('window', 'document', block[1])(fakeWindow, fakeDocument);
check(fakeWindow.quworkStateLabel({disabled: true}) === '已停用', 'state label disabled');
check(fakeWindow.quworkStateLabel({needs_relogin: true}) === '需重新登录', 'state label relogin');
check(fakeWindow.quworkStateLabel({cooling: true}) === '冷却中', 'state label cooling');
check(fakeWindow.quworkStateLabel({}) === '可用', 'state label healthy');
check(typeof fakeWindow.loadQuworkOverview === 'function', 'loadQuworkOverview is exported');

console.log('quwork dashboard UI assertions passed (' + checks + ' checks)');
