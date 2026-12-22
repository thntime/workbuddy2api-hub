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

function blockForId(id) {
  const at = html.indexOf('id="' + id + '"');
  if (at < 0) return '';
  const close = html.indexOf('</div>', at);
  return close < 0 ? html.slice(at) : html.slice(at, close);
}

// TAB-01：next 的可见「版本视图」、隐藏的下拉、名称表、总览第五张卡都要认识 QuWork。
check(blockForId('nextGatewayRealmSwitch').includes('data-realm="quwork"'),
      'next gateway switch includes QuWork');
check(blockForId('nextAccountsRealmSwitch').includes('data-realm="quwork"'),
      'next accounts switch includes QuWork');
check(blockForId('nextRealmMenu').includes('data-realm="quwork"'),
      'next realm menu includes QuWork');
check(html.includes('id="nextGatewayRealmQuwork"') && html.includes('id="nextAccountsRealmQuwork"'),
      'next gateway/accounts need stable QuWork button ids');
check(/id="tabQuwork"[^>]*onclick="switchViewRealm\('quwork'\)"/.test(html) &&
      html.includes('id="tabQuworkViewBadge"'), 'overview is missing its QuWork view card');
check(/r === "quwork" && isQuworkView/.test(script), 'next switch active state does not know QuWork');
check(/function nextRealmLabel\(\)\{[\s\S]{0,600}quwork/.test(script),
      'nextRealmLabel does not know QuWork');
{
  const at = script.indexOf('var REALM_LABELS =');
  check(at >= 0 && /quwork\s*:\s*['"]QuWork['"]/.test(script.slice(at, at + 600)),
        'REALM_LABELS does not know QuWork');
}
check(/accounts: \{ title: '账号', desc: '[^']*QuWork[^']*' \}/.test(script),
      'accounts page description omits QuWork');
{
  const navRowsStart = script.indexOf('function navPageRows(){');
  const navRowsEnd = script.indexOf('function navPageLabel(', navRowsStart);
  const navRowsBlock = navRowsStart >= 0 && navRowsEnd > navRowsStart
    ? script.slice(navRowsStart, navRowsEnd) : '';
  check(navRowsBlock.includes('__NEXT_UI__') && navRowsBlock.includes('#nextNav') &&
        navRowsBlock.includes('data-next-tab'),
        'next page visibility list still reads only the old .main-nav (misses overview)');
  check(script.includes('if(pageHidden(currentMainTab)) switchMainTab(currentMainTab);'),
        'hidden current page must be re-routed after the next accounts layout is restored');
  check(html.includes('html[data-ui="next"] .main-page.active[hidden]{display:none!important}'),
        'next hidden page is still shown by its active display rule');
}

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

[['/quwork/accounts/login/sms/send', 'phone code send'],
 ['/quwork/accounts/login/sms', 'phone code login'],
 ['/quwork/accounts/login/wechat/start', 'wechat QR start'],
 ['/quwork/accounts/login/wechat/poll', 'wechat QR poll']].forEach(function(pair) {
  check(script.includes(pair[0]), 'missing dashboard call ' + pair[0] + ' (' + pair[1] + ')');
});
['quworkLoginModal', 'quworkLoginTabPhone', 'quworkLoginTabWechat',
 'quworkLoginPhoneInput', 'quworkLoginCodeInput', 'quworkLoginSendCodeBtn',
 'quworkLoginQr', 'quworkLoginWechatHint', 'quworkLoginBindHint'].forEach(function(id) {
  check(html.includes('id="' + id + '"'), 'missing QuWork login UI id ' + id);
});
['quworkOpenLogin', 'quworkLoginTab', 'quworkSendCode', 'quworkPhoneLogin',
 'quworkStartWechat', 'quworkCloseLogin'].forEach(function(name) {
  check(script.includes('window.' + name + ' ='), 'missing QuWork login function ' + name);
});
check(html.includes('"手机号登录": "Sign in with phone"'), 'English phone-login label');
check(html.includes('"微信扫码登录": "Sign in with WeChat QR code"'), 'English WeChat-login label');
check(html.includes('"手机号登录": "手機號登入"'), 'Traditional phone-login label');
check(html.includes('"微信扫码登录": "微信掃碼登入"'), 'Traditional WeChat-login label');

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
