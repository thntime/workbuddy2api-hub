/* QuWork 第五出口在看板上的接线契约：设置开关、视图入口、账号区与三语文案。
 * Run with Node: node tests/_test_quwork_ui.js
 */
'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const {dashboardHtml, dashboardScript} = require('./_dashboard_source.js');

// 生产由 backend/wb_panel_assets.py 展开 <!--wb-panel:...--> 注释；这里按同一约定
// 只展开 QuWork 的两份资产（css/js），其余 96 个 JS 套件继续读 raw dashboard，互不影响。
function expandQuworkAssets(text) {
  return text.replace(/<!--wb-panel:(quwork-accounts\.(?:css|js))-->/g, function(_, name) {
    return fs.readFileSync(path.join(__dirname, '..', 'frontend', 'web', name), 'utf8');
  });
}
const rawHtml = dashboardHtml();
const html = expandQuworkAssets(rawHtml);
const script = expandQuworkAssets(dashboardScript());
let checks = 0;

function check(ok, label) {
  assert.ok(ok, label);
  checks += 1;
}

// 出口元数据单一来源：把 REALM_META 及其 helper 从脚本里切出来真跑（离线纯函数）。
function buildRealmMetaApi() {
  const helperStart = script.indexOf('/* ---- 出口元数据单一来源（REALM_META） ----');
  const helperEndMarker = '/* ---- /REALM_META ---- */';
  const helperEnd = script.indexOf(helperEndMarker, helperStart);
  const helperSrc = (helperStart >= 0 && helperEnd > helperStart)
    ? script.slice(helperStart, helperEnd + helperEndMarker.length) : '';
  const labelStart = script.indexOf('function realmLabel(r){');
  const labelEnd = script.indexOf('/* 用量页的统计范围', labelStart);
  const labelSrc = (labelStart >= 0 && labelEnd > labelStart) ? script.slice(labelStart, labelEnd) : '';
  const badgeStart = script.indexOf('function keyRealmBadge(realm, px){');
  const badgeEnd = script.indexOf('function renderKeyRows()', badgeStart);
  const badgeSrc = (badgeStart >= 0 && badgeEnd > badgeStart) ? script.slice(badgeStart, badgeEnd) : '';
  const win = {REALM_OPTIONS: ['intl', 'cn']};
  const factory = new Function('window',
    helperSrc + '\n' + labelSrc + '\n' + badgeSrc
    + '\nreturn {REALM_META, REALM_ORDER, realmMeta, realmEnabled, realmShortLabel, realmKeyLabel,'
    + ' realmBadgeClass, realmKeyChoices, realmLabelsMap, realmLabel, keyRealmBadge};');
  return {api: factory(win), win: win, helperSrc: helperSrc};
}
const realmMeta = buildRealmMetaApi();
const realmApi = realmMeta.api;

check(Boolean(realmMeta.helperSrc) && realmApi.REALM_ORDER.join(',') === 'intl,cn,codearts,raccoon,quwork',
      'REALM_META must be the single ordered exit registry');
check(realmApi.REALM_META.quwork && realmApi.REALM_META.quwork.label === 'QuWork' &&
      realmApi.REALM_META.quwork.shortLabel === 'QuWork' &&
      realmApi.REALM_META.quwork.keyLabel === '固定 QuWork 出口' &&
      realmApi.REALM_META.quwork.badgeClass === 'realm-badge-quwork',
      'REALM_META.quwork must carry label/shortLabel/keyLabel/badgeClass');
check(realmApi.realmKeyLabel('quwork') === '固定 QuWork 出口' &&
      realmApi.realmKeyLabel('codearts') === '固定 CodeArts 出口' &&
      realmApi.realmKeyLabel('raccoon') === '固定小浣熊出口' &&
      realmApi.realmKeyLabel('') === '跟随面板切换',
      'realmKeyLabel must derive fixed-exit copy from REALM_META');
check(realmApi.realmBadgeClass('quwork') === 'realm-badge-quwork' &&
      realmApi.realmShortLabel('quwork') === 'QuWork' &&
      realmApi.realmShortLabel('cn') === '国内' &&
      realmApi.realmShortLabel('intl') === '国际',
      'realmBadgeClass/realmShortLabel must derive from REALM_META');
check(realmApi.keyRealmBadge('quwork') ===
      '<span class="realm-badge-quwork" style="font-size:11px">固定 QuWork 出口</span>' &&
      realmApi.keyRealmBadge('raccoon').includes('realm-badge-raccoon') &&
      realmApi.keyRealmBadge('').includes('跟随面板切换'),
      'keyRealmBadge must render table-driven fixed-exit badges');
check(realmApi.realmLabel('quwork') === 'QuWork' && realmApi.realmLabel('codearts') === 'CodeArts' &&
      realmApi.realmLabel('raccoon') === '小浣熊' && realmApi.realmLabel('all') === '全部',
      'realmLabel must derive labels from REALM_META');
check(JSON.stringify(realmApi.realmLabelsMap()) ===
      JSON.stringify({intl: '国际版', cn: '国内版', codearts: 'CodeArts', raccoon: '小浣熊', quwork: 'QuWork', all: '全部'}),
      'realmLabelsMap must cover every exit from REALM_META');
{
  const win = realmMeta.win;
  win.REALM_OPTIONS = ['intl', 'cn'];
  check(!realmApi.realmKeyChoices('').some(function(c) { return c[0] === 'quwork'; }),
        'disabled QuWork must not appear in new-key exit select');
  check(realmApi.realmKeyChoices('quwork').some(function(c) { return c[0] === 'quwork' && c[1] === '固定 QuWork 出口'; }),
        'bound QuWork must remain selectable even when disabled');
  check(realmApi.realmKeyChoices('raccoon').some(function(c) { return c[0] === 'raccoon'; }),
        'bound Raccoon must remain selectable even when disabled');
  win.REALM_OPTIONS = ['intl', 'cn', 'codearts', 'raccoon', 'quwork'];
  check(realmApi.realmKeyChoices('').map(function(c) { return c[0]; }).join(',') === ',intl,cn,codearts,raccoon,quwork',
        'enabled key exit select order must come from REALM_META');
  win.REALM_OPTIONS = ['intl', 'cn'];
}

check(rawHtml.includes('<style id="quwork-accounts-css">\n<!--wb-panel:quwork-accounts.css-->\n</style>') &&
      rawHtml.includes('<script id="quwork-panel-js">\n<!--wb-panel:quwork-accounts.js-->\n</script>'),
      'QuWork CSS/JS must move to wb_panel_assets markers while keeping the outer style/script ids');
check(html.includes('<style id="quwork-accounts-css">') && html.includes('/* ---- QuWork 账号表') &&
      html.includes('<script id="quwork-panel-js">') && html.includes('window.QuWorkAccounts = {'),
      'QuWork assets must expand into the styled/scripted dashboard like production');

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
check(/function nextRealmLabel\(\)\{[\s\S]{0,300}realmLabel\(/.test(script) &&
      realmApi.realmLabel('quwork') === 'QuWork',
      'nextRealmLabel must derive QuWork from REALM_META-backed realmLabel');
{
  const at = script.indexOf('var REALM_LABELS =');
  const labelsBlock = at >= 0 ? script.slice(at, at + 160) : '';
  check(labelsBlock.includes('realmLabelsMap()') && realmApi.realmLabelsMap().quwork === 'QuWork',
        'REALM_LABELS must be derived from REALM_META and know QuWork');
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
 'setQuworkStreamTimeout', 'setQuworkHint',
 'quworkImportInput', 'quworkAccounts', 'quworkAcctCount'].forEach(function(id) {
  check(html.includes('id="' + id + '"'), 'missing UI id ' + id);
});
check(!html.includes('quworkEnabledToggle') &&
      !script.includes('QuWorkAccounts.setEnabled') &&
      !script.includes('setEnabled'),
      'QuWork account-section exit switch and its setEnabled handler are gone');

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
check(script.includes('window.QuWorkAccounts = {') && !/window\.quwork[A-Z]/.test(script) &&
      !/window\.(?:QUWORK_|toggleQuwork|clearQuworkFilters|loadQuworkOverview)/.test(script),
      'QuWork state/actions must live only on window.QuWorkAccounts, not broad window globals');
check(html.includes('"手机号登录": "Sign in with phone"'), 'English phone-login label');
check(html.includes('"微信扫码登录": "Sign in with WeChat QR code"'), 'English WeChat-login label');
check(html.includes('"手机号登录": "手機號登入"'), 'Traditional phone-login label');
check(html.includes('"微信扫码登录": "微信掃碼登入"'), 'Traditional WeChat-login label');

check(html.includes('onclick="QuWorkAccounts.importAccount(this)"') &&
      html.includes('onclick="QuWorkAccounts.saveSettings(this)"') &&
      html.includes('onclick="QuWorkAccounts.testConnection(this)"') &&
      html.includes('onclick="QuWorkAccounts.refreshCredits(this)"') &&
      html.includes('onclick="QuWorkAccounts.checkinAll(this)"'),
      'QuWork settings/import/toolbar handlers must call the QuWorkAccounts namespace');

check(script.includes('const isQuworkView = (window.VIEW_REALM === "quwork");'), 'quwork view flag');
check(script.includes('isExternalView = isCodeartsView || isRaccoonView || isQuworkView;'),
      'quwork counts as external view');
check(realmApi.realmLabel('quwork') === 'QuWork' && realmApi.realmLabel('codearts') === 'CodeArts' &&
      realmApi.realmLabel('raccoon') === '小浣熊' && realmApi.realmLabel('all') === '全部',
      'realmLabel must know every exit through REALM_META');
check(script.includes("r === \"quwork\"") && script.includes('window.QuWorkAccounts.ensureLoaded(true)'),
      'switchViewRealm routes quwork through the QuWorkAccounts ensureLoaded wrapper');
check(html.includes('"Enable the QuWork exit"'), 'English dictionary has quwork switch');
check(html.includes('"啟用 QuWork 出口"'), 'Traditional Chinese dictionary has quwork switch');
check(script.includes("'quwork'"), 'quwork literal present in script');
check(html.includes('QuWork 账号'), 'accounts panel title');
check(html.includes('<h2 class="acct-title-row" title="QuWork 网页版登录态接入的第五个出口；按会话粘性与积分动态调度">')
      && html.includes('<em id="quworkAcctCount" class="acct-count-pill"></em>')
      && html.includes(':is(#workbuddyAccountsSection,#codeartsAccountsSection,#raccoonAccountsSection,#quworkAccountsSection) h2.acct-title-row'),
      'QuWork account heading uses the same acct-title-row/count-pill style as other exits');
check(html.includes('quwork-chat-auth'), 'import placeholder explains the web login JSON');

// The tiny state helper is extracted from the shipped script and run for real.
const block = html.match(/<script id="quwork-panel-js">([\s\S]*?)<\/script>/);
check(Boolean(block), 'quwork panel script block exists');
const fakeWindow = {};
const fakeDocument = {readyState: 'loading', addEventListener() {}, getElementById() { return null; }};
new Function('window', 'document', block[1])(fakeWindow, fakeDocument);
const fakeApi = fakeWindow.QuWorkAccounts;
check(Boolean(fakeApi) && typeof fakeApi === 'object', 'QuWorkAccounts namespace is exported');
check(Object.keys(fakeWindow).every(function(k) { return k === 'QuWorkAccounts'; }),
      'QuWork block must not leak old window.quwork*/QUWORK_* globals: ' + Object.keys(fakeWindow).join(','));
check(fakeApi.stateLabel({disabled: true}) === '已停用', 'state label disabled');
check(fakeApi.stateLabel({needs_relogin: true}) === '需重新登录', 'state label relogin');
check(fakeApi.stateLabel({cooling: true}) === '冷却中', 'state label cooling');
check(fakeApi.stateLabel({}) === '可用', 'state label healthy');
check(typeof fakeApi.ensureLoaded === 'function' && typeof fakeApi.accounts === 'function' &&
      typeof fakeApi.overview === 'function', 'QuWorkAccounts exposes accounts()/ensureLoaded()/overview()');
const fakeMethods = ['stateLabel', 'accountStateKey', 'checkinLabel', 'healthy', 'matchesFilters',
  'filteredAccounts', 'visibleAccounts', 'selectionUids', 'clearSelection', 'scopeUids',
  'toggleSelection', 'toggleSelAll', 'filterChange', 'clearFilters', 'toggleGroupView',
  'toggleGroupCollapse', 'focusGroup', 'changePage', 'gotoPage', 'rowHtml', 'render', 'reportResults',
  'probeAll', 'checkinAll', 'refreshCredits', 'testAll', 'keepalive', 'clearCooldownAll', 'setAll',
  'deleteSelected', 'setGroupEnabled', 'accountAction', 'setProxy', 'setWeight', 'setReserve',
  'editGroup', 'editNote', 'editDisabledModels', 'creditsDetail', 'toggleAdvanced', 'toggleSection',
  'toggleImportBox', 'importAccount', 'saveSettings', 'testConnection', 'openLogin',
  'loginTab', 'closeLogin', 'sendCode', 'phoneLogin', 'startWechat', 'load', 'refresh', 'isLoaded',
  'usageByAccount', 'usageToday', 'filters', 'setFilters'];
const fakeMissing = fakeMethods.filter(function(name) { return typeof fakeApi[name] !== 'function'; });
check(fakeMissing.length === 0, 'QuWorkAccounts namespace missing methods: ' + fakeMissing.join(','));
check(!('setEnabled' in fakeApi), 'QuWorkAccounts must not export the account-section exit switch handler');
['openLogin', 'loginTab', 'sendCode', 'phoneLogin', 'startWechat', 'closeLogin'].forEach(function(name) {
  check(typeof fakeApi[name] === 'function', 'QuWorkAccounts missing login method ' + name);
});
['ensureLoaded', 'load', 'refresh', 'accounts', 'overview', 'isLoaded', 'healthy'].forEach(function(name) {
  check(typeof fakeApi[name] === 'function', 'QuWorkAccounts missing state method ' + name);
});

// 保留积分：单账号覆盖优先；覆盖留空时 placeholder 显示设置里继承到的 reserve_limit。
const qwReserveRow = extra => fakeApi.rowHtml(Object.assign(
  {uid: 'qw-reserve', nickname: 'QuWork保留', disabled: false}, extra));
const qwInheritedRow = qwReserveRow({reserve_credits: null, reserve_limit: 77});
check(qwInheritedRow.includes('placeholder="77"'), 'QuWork 空覆盖时 placeholder 应显示继承的 77');
check(!qwInheritedRow.includes('placeholder="不保留"'), 'QuWork 继承 77 时不能显示不保留');
check(qwInheritedRow.includes('data-sort="77"'), 'QuWork 继承门槛应参与排序值');
const qwOverrideRow = qwReserveRow({reserve_credits: 20, reserve_limit: 77});
check(qwOverrideRow.includes('value="20"') && qwOverrideRow.includes('placeholder=""'),
      'QuWork 有单账号覆盖时应显示 20 而不是继承值');
check(qwReserveRow({reserve_credits: null, reserve_limit: 0}).includes('placeholder="不保留"'),
      'QuWork 继承到的门槛为 0 时仍显示不保留');
const qwZeroOverrideRow = qwReserveRow({reserve_credits: 0, reserve_limit: 77});
check(qwZeroOverrideRow.includes('value="0"') && !qwZeroOverrideRow.includes('placeholder="77"'),
      'QuWork 显式覆盖 0 时不能回落成继承的 77');

// ---- QuWork 账号区补齐（08:40 任务）：共享组件、工具栏、列、反馈、真实接口契约 ----
const qwSectionStart = html.indexOf('id="quworkAccountsSection"');
const qwSectionEnd = html.indexOf('id="quworkLoginModal"');
const qwSection = (qwSectionStart >= 0 && qwSectionEnd > qwSectionStart)
  ? html.slice(qwSectionStart, qwSectionEnd) : '';
check(qwSection.length > 0, 'quwork section slice found');
['quworkSearchFilter', 'quworkStatusFilter', 'quworkGroupFilter', 'chooseQuworkCols', 'quworkToolbar',
 'btnQuworkProbe', 'btnQuworkCheckin', 'btnQuworkCredits', 'btnQuworkTest', 'btnQuworkKeepalive',
 'btnQuworkClearCooldown', 'btnQuworkMore', 'quworkAdvancedTools', 'btnQuworkBulkEnable',
 'btnQuworkBulkDisable', 'btnQuworkBulkDelete', 'btnQuworkGroupView', 'quworkActionSummary',
 'quworkImportBox'].forEach(function(id) {
  check(qwSection.includes('id="' + id + '"'), 'quwork account area missing #' + id);
});
check(!qwSection.includes('quworkEnabledToggle') && !qwSection.includes('setEnabled'),
      'quwork account area must not contain the exit switch or helper');
check(qwSection.includes('class="console-filterbar acct-filterbar"'), 'quwork uses the shared console filterbar');
check(qwSection.includes('class="console-search"'), 'quwork search box uses the shared console-search style');
check(qwSection.includes('class="toolbar"') || qwSection.includes('class="toolbar" id="quworkToolbar"'),
      'quwork toolbar uses the shared toolbar');
check(qwSection.includes('class="tb-advanced is-collapsed"'), 'quwork advanced tools use tb-advanced');
check(!qwSection.includes('border-collapse:collapse'), 'quwork accounts must not keep the old inline table');
['签到记录', '全员探测', '全员签到', '刷新积分', '测试', '保活', '清冷却'].forEach(function(label) {
  check(qwSection.includes(label), 'quwork toolbar missing ' + label);
});
check(qwSection.includes('onclick="openActivityHistory()"'), 'quwork 签到记录 opens the shared activity history modal');
check(qwSection.includes('QuWorkAccounts.probeAll(this)') && qwSection.includes('QuWorkAccounts.checkinAll(this)') &&
      qwSection.includes('QuWorkAccounts.refreshCredits(this)') && qwSection.includes('QuWorkAccounts.testAll(this)') &&
      qwSection.includes('QuWorkAccounts.keepalive(this)') && qwSection.includes('QuWorkAccounts.clearCooldownAll(this)'),
      'quwork toolbar buttons must call the QuWorkAccounts namespace');
check(html.includes('id="quworkColumnDialog"') && html.includes('id="quworkColumnChoices"'),
      'quwork column chooser dialog exists');
['分组', '禁用模型', '备注', '状态', '签到', '出口', '权重', '保留积分', '积分', '总用量', '今日用量', '操作'].forEach(function(col) {
  check(script.includes('data-label="' + col + '"'), 'quwork rendered rows missing data-label ' + col);
});
check(script.includes('class="data-cards account-cards"') && script.includes('id="quworkAccountsTable"'),
      'quwork renders the shared account-cards table');
check(script.includes("storageKey: 'wb.quwork.hiddenColumns'") && script.includes("prefix: 'qw-hide-'"),
      'quwork column visibility is wired into setupColumnChooser');
check(html.includes('#quworkAccounts.qw-hide-3') && html.includes('#quworkAccounts.qw-hide-14'),
      'quwork column visibility CSS covers the table columns');
check(html.includes('#quworkAccounts table.account-cards td:nth-child(2){display:flex'),
      'quwork mobile card layout restores the account cell');
check(html.includes('html[data-ui="next"] #quworkAccounts .a2-row-actions'),
      'quwork next-layout row actions share the compact switch/test/more treatment');

// 390 手机工具栏：.tb-quick 必须是独立整行、换行排布；按钮保持横排、不被压成竖排/裁切
const qwCssStart = html.indexOf('<style id="quwork-accounts-css">');
const qwCssEnd = html.indexOf('</style>', qwCssStart);
const qwCss = (qwCssStart >= 0 && qwCssEnd > qwCssStart) ? html.slice(qwCssStart, qwCssEnd) : '';
const qwQuickRuleStart = qwCss.indexOf('#quworkAccountsBody #quworkToolbar .tb-group.tb-quick{');
const qwQuickRule = qwQuickRuleStart >= 0 ? qwCss.slice(qwQuickRuleStart, qwCss.indexOf('}', qwQuickRuleStart) + 1) : '';
check(/flex-wrap\s*:\s*wrap/.test(qwQuickRule) && /width\s*:\s*100%/.test(qwQuickRule) && /flex\s*:\s*1\s+0\s+100%/.test(qwQuickRule),
      'quwork mobile toolbar: .tb-quick must take its own full-width wrapping row');
const qwQuickBtnStart = qwCss.indexOf('#quworkAccountsBody #quworkToolbar .tb-quick button.sec{');
const qwQuickBtnRule = qwQuickBtnStart >= 0 ? qwCss.slice(qwQuickBtnStart, qwCss.indexOf('}', qwQuickBtnStart) + 1) : '';
check(/white-space\s*:\s*nowrap/.test(qwQuickBtnRule) && /flex\s*:\s*0\s+0\s+auto/.test(qwQuickBtnRule),
      'quwork mobile toolbar: .tb-quick buttons must stay horizontal and unsqueezed');
check(qwCss.includes('#quworkAccountsBody #quworkToolbar{') && /#quworkAccountsBody #quworkToolbar\{[^}]*flex-wrap:wrap/.test(qwCss),
      'quwork mobile toolbar must wrap instead of clipping at 390');
check(qwCss.includes('#quworkAccountsBody #quworkToolbar .tb-group{') && /max-width\s*:\s*100%/.test(qwCss),
      'quwork mobile toolbar groups must be allowed to shrink to the viewport');

// 设置页单账号并发：QuWork 后端 1–50
check(/id="setQuworkMaxConcurrent"[^>]*max="50"/.test(html), 'quwork max concurrency input must allow 50');
check(!/id="setQuworkMaxConcurrent"[^>]*max="10"/.test(html), 'quwork max concurrency input still capped at 10');

// API Key：出口选项/徽章/已删除徽章/账号白名单/模型目录/媒体目录
const keyRealmFn = script.slice(script.indexOf('function keyRealmBadge('), script.indexOf('function renderKeyRows()'));
check(keyRealmFn.includes('REALM_META[realm]') && keyRealmFn.includes('realmBadgeClass(realm)') &&
      keyRealmFn.includes('realmKeyLabel(realm)'),
      'keyRealmBadge must derive quota label/badge from REALM_META');
check(realmApi.keyRealmBadge('quwork') === '<span class="realm-badge-quwork" style="font-size:11px">固定 QuWork 出口</span>',
      'keyRealmBadge(quwork) must render the QuWork fixed-exit badge');
check(realmApi.keyRealmBadge('codearts').includes('固定 CodeArts 出口') &&
      realmApi.keyRealmBadge('raccoon').includes('固定小浣熊出口') &&
      realmApi.keyRealmBadge('intl').includes('固定国际版出口') &&
      realmApi.keyRealmBadge('cn').includes('固定国内版出口'),
      'keyRealmBadge must keep every existing fixed-exit label');
const keyRowsFn = script.slice(script.indexOf('function renderKeyRows()'), script.indexOf('function apiKeyExampleText('));
check(keyRowsFn.includes('realmKeyChoices(row.realm)'),
      'API Key edit exit select must be built from REALM_META helper');
const deletedFn = script.slice(script.indexOf('function renderDeletedKeyRows()'), script.indexOf('function keyRealmBadge('));
check(deletedFn.includes('realmKeyLabel(k.realm)') &&
      realmApi.realmKeyLabel('quwork') === '固定 QuWork 出口',
      'deleted API key rows must derive QuWork label from REALM_META');
const keyCatalogFn = script.slice(script.indexOf('async function loadKeyModelCatalog('), script.indexOf('async function loadKeyExtraModelCatalog('));
check(keyCatalogFn.includes("includes('quwork')") && keyCatalogFn.includes("realms.push('quwork')"),
      'API Key model catalog must include the QuWork realm when enabled');
const keyExtraFn = script.slice(script.indexOf('async function loadKeyExtraModelCatalog('), script.indexOf('async function renderKeyPickers('));
check(keyExtraFn.includes("bound === 'quwork'"), 'API Key extra media catalog must handle bound QuWork keys explicitly');
const keyPickersFn = script.slice(script.indexOf('async function renderKeyPickers('), script.indexOf('function toggleKeyModel('));
check(keyPickersFn.includes('REALM_META[m._realm]') && keyPickersFn.includes('realmBadgeClass(m._realm)') &&
      realmApi.realmShortLabel('quwork') === 'QuWork',
      'API Key model picker must tag QuWork models from REALM_META');
check(keyPickersFn.includes('window.QuWorkAccounts.ensureLoaded') && keyPickersFn.includes('window.QuWorkAccounts.accounts()') &&
      keyPickersFn.includes("realm: 'quwork'"),
      'API Key account whitelist must merge QuWorkAccounts.accounts() after ensureLoaded()');

// 互备模型表：quwork 列、读回、加行、保存
const umStart = script.indexOf('window.UNIFIED_MODELS = {}');
const umEnd = script.indexOf('function _statsAliasRowHtml(');
const umBlock = script.slice(umStart, umEnd);
check(umBlock.includes('_umRowHtml(name, cn, intl, ca, rac, qw)'), 'unified model row builder signature lacks quwork');
check(umBlock.includes("inp('um-quwork',qw"), 'unified model row builder lacks the um-quwork input');
check(umBlock.includes('addUnifiedModelRow(name, cn, intl, ca, rac, qw)'), 'addUnifiedModelRow signature lacks quwork');
check(umBlock.includes('m.quwork') && umBlock.includes("['.um-quwork','quwork']"),
      'unified models read/save map lacks quwork');
check(html.includes('class="tw-settings-th um-quwork-col">QuWork</th>') &&
      html.includes('<col class="um-quwork-col"'),
      'unified models table lacks a QuWork column');
check(html.includes('class="tw-help"') && html.includes('QuWork'), 'unified models help text should mention QuWork');

// 活动记录：QuWork 账号下拉与签到显示
check(/ACTIVITY_REALM_LABEL = \{[^}]*quwork:\s*'QuWork'/.test(script), 'ACTIVITY_REALM_LABEL lacks QuWork');
check(/task === 'checkin' && r\.realm === 'quwork'/.test(script) && script.includes("return 'QuWork 签到';"),
      'activityTaskLabel lacks QuWork check-in label');
const activityAccountsFn = script.slice(script.indexOf('function renderActivityAccounts()'), script.indexOf('function activityTime('));
check(activityAccountsFn.includes('window.QuWorkAccounts.accounts()') && activityAccountsFn.includes('QuWork'),
      'renderActivityAccounts must list QuWork accounts');
const activityFiltersFn = script.slice(script.indexOf('function renderActivityFilters()'), script.indexOf('function activityHistoryRow('));
check(activityFiltersFn.includes('window.QuWorkAccounts.accounts()') && activityFiltersFn.includes('QuWork'),
      'legacy activity modal account dropdown must list QuWork accounts');
const openActivityFn = script.slice(script.indexOf('function openActivityHistory('), script.indexOf('function closeActivityHistory('));
check(openActivityFn.includes('window.QuWorkAccounts.ensureLoaded') && openActivityFn.includes('window.QuWorkAccounts.isLoaded'),
      'openActivityHistory must load QuWork accounts through QuWorkAccounts when missing');
const activityRowFn = script.slice(script.indexOf('function activityHistoryRow('), script.indexOf('function renderActivityHistory('));
check(activityRowFn.includes('activityTaskLabel(row)'), 'legacy activity rows must use activityTaskLabel for QuWork');

// 其它硬编码出口枚举：健康/模型目录/网关初始值
const updateHealthFn = script.slice(script.indexOf('function updateHealth(){'), script.indexOf('async function refresh(){', script.indexOf('function updateHealth(){')));
check(/health\.hidden = !\[[^\]]*'quwork'[^\]]*\]\.includes\(realm\)/.test(script),
      'pulse health.hidden list still ignores QuWork');
check(updateHealthFn.includes('quwork') && updateHealthFn.includes('window.QuWorkAccounts.accounts()'),
      'pulse health has no QuWork status branch');
check(script.includes("'/quwork/models/refresh'") && script.includes('QuWork 模型目录'),
      'refreshModelCatalog has no QuWork branch');
const consoleHealthFn = script.slice(script.indexOf('function renderConsoleAccountHealth('), script.indexOf('function renderConsoleUsageChart('));
check(consoleHealthFn.includes('quwork') || consoleHealthFn.includes('QuWork'),
      'console account health still only knows intl/cn');
check(/window\.ACTIVE_GATEWAY_REALM = REALM_ORDER\.includes\(initialGatewayRealm\)/.test(script) &&
      realmApi.REALM_ORDER.includes('quwork'),
      'initial ACTIVE_GATEWAY_REALM must be derived from REALM_META order (including QuWork)');

// 行为测试：用 vm 风格 stub 真跑 quwork-panel-js（DOM 与 postJSON/getJSON 全部是离线 stub）
function qwDoc() {
  const els = {};
  function ensure(id) {
    if (!els[id]) {
      els[id] = {id: id, innerHTML: '', textContent: '', value: '', hidden: false, checked: false, disabled: false,
        style: {}, dataset: {},
        classList: {add() {}, remove() {}, toggle() {}, contains() { return false; }},
        setAttribute() {}, getAttribute() { return null; }, addEventListener() {},
        querySelectorAll() { return []; }, querySelector() { return null; }};
    }
    return els[id];
  }
  return {els: els, readyState: 'complete', addEventListener() {},
    getElementById: function(id) { return ensure(id); },
    querySelectorAll: function() { return []; },
    createElement: function() { return ensure('created_' + Object.keys(els).length); },
    body: {appendChild() {}}, documentElement: {getAttribute() { return null; }, setAttribute() {}}};
}
function makeQuworkPanel(overview, routes, opts) {
  const doc = qwDoc();
  const calls = [];
  const toasts = [];
  const routesPost = (routes && routes.post) || {};
  const routesGet = (routes && routes.get) || {};
  async function postJSON(url, body) {
    const copy = body === undefined ? null : JSON.parse(JSON.stringify(body || {}));
    calls.push({url: url, body: copy, get: false});
    let r = routesPost[url];
    if (typeof r === 'function') r = r(JSON.parse(JSON.stringify(body || {})));
    if (r instanceof Error) throw r;
    if (r !== undefined) return JSON.parse(JSON.stringify(r));
    return {ok: true};
  }
  async function getJSON(url) {
    calls.push({url: url, body: null, get: true});
    if (url === '/settings') return {};
    let r = routesGet[url];
    if (typeof r === 'function') r = r(url);
    if (r !== undefined) return r;
    if (url === '/quwork/overview') return overview;
    if (url === '/usage/by-account') return (routes && routes.usage) || {accounts: [], today: {}};
    return {};
  }
  function toast(m, k) { toasts.push({m: String(m), k: k}); }
  const fn = new Function('window', 'document', 'postJSON', 'getJSON', 'toast', 'fmt', 'fmtCompact',
    'fmtCredits', 'POLL_READ', block[1]);
  const w = {};
  fn(w, doc, postJSON, getJSON, toast, undefined, undefined, undefined, {revalidate: true});
  if (overview && !(opts && opts.seed === false)) w.QuWorkAccounts.render(overview);
  return {w: w, doc: doc, els: doc.els, calls: calls, toasts: toasts,
    summary: function() { return doc.els.quworkActionSummary ? doc.els.quworkActionSummary.textContent : ''; },
    posts: function() { return calls.filter(function(c) { return !c.get; }); }};
}
function quworkOverviewFixture() {
  return {ok: true, enabled: true, accounts: [
    {uid: '101', nickname: 'Alpha', username: 'alpha', group: 'G1', note: '', weight: 1, disabled: false,
     tasks_enabled: true, active_concurrent: 1, max_concurrent: 5, credits: {remain: 12.5},
     checkin: {status: 'already_claimed', ok: true, checked_at: '2026-12-23T08:00:00', message: '今日已签到'},
     proxy_slot: '', disabled_models: []},
    {uid: '102', nickname: 'Beta', username: 'beta', group: 'G1', note: '备用', weight: 3, disabled: false,
     tasks_enabled: true, active_concurrent: 0, max_concurrent: 5, cooling: true, credits: {remain: 99},
     checkin: {status: 'claimable', ok: false, message: '今日可领'},
     proxy_slot: '', disabled_models: ['x']},
    {uid: '103', nickname: 'Gamma', username: 'gamma', group: 'G2', note: '', weight: 2, disabled: true,
     tasks_enabled: false, active_concurrent: 0, max_concurrent: 5, credits: null, checkin: null,
     proxy_slot: '', disabled_models: []},
    {uid: '104', nickname: 'Delta', username: 'delta', group: '', note: '', weight: 1, disabled: false,
     tasks_enabled: true, active_concurrent: 2, max_concurrent: 5, last_error: '上游 500 boom',
     credits: {remain: 3}, checkin: {status: 'wechat_required', ok: false, message: '需先绑定微信'},
     proxy_slot: '', disabled_models: []}
  ]};
}

(async function() {
  // 0) 窄接口：accounts()/ensureLoaded()/refresh() 的缓存语义与健康口径
  {
    const ov = quworkOverviewFixture();
    const p = makeQuworkPanel(ov, {}, {seed: false});
    const api = p.w.QuWorkAccounts;
    const overviewCalls = function() {
      return p.calls.filter(function(c) { return c.get && c.url === '/quwork/overview'; }).length;
    };
    check(api.isLoaded() === false && api.overview() === null && api.accounts().length === 0,
          'QuWorkAccounts starts unloaded with empty accounts()');
    const loaded = await api.ensureLoaded();
    check(loaded === ov && api.isLoaded() === true && api.overview() === ov,
          'ensureLoaded() must fetch and expose the overview');
    check(api.accounts().length === 4 && api.accounts()[0].uid === '101',
          'accounts() must return the loaded overview accounts');
    check(p.els.quworkAcctCount.textContent === 'QuWork · 启用 3/4',
          'QuWork account count uses the same green pill wording as other exits: ' + p.els.quworkAcctCount.textContent);
    check(overviewCalls() === 1, 'ensureLoaded() must fetch /quwork/overview once');
    await api.ensureLoaded();
    check(overviewCalls() === 1, 'ensureLoaded() must reuse an already loaded overview');
    await api.refresh();
    check(overviewCalls() === 2 && api.isLoaded() === true, 'refresh() must reload /quwork/overview');
    check(api.healthy(ov.accounts[0]) === true && api.healthy(ov.accounts[2]) === false &&
          api.healthy(ov.accounts[3]) === false,
          'healthy() must keep the shared QuWork health rule');
  }

  // 1) 状态 / 签到标签 / 筛选 / 多选范围
  {
    const ov = quworkOverviewFixture();
    const p = makeQuworkPanel(ov);
    const w = p.w;
    check(w.QuWorkAccounts.accountStateKey({disabled: true}) === 'disabled', 'quwork state key: disabled');
    check(w.QuWorkAccounts.accountStateKey({needs_relogin: true}) === 'relogin', 'quwork state key: relogin');
    check(w.QuWorkAccounts.accountStateKey({cooling: true}) === 'cooling', 'quwork state key: cooling');
    check(w.QuWorkAccounts.accountStateKey({last_error: 'boom'}) === 'error', 'quwork state key: error');
    check(w.QuWorkAccounts.accountStateKey({}) === 'healthy', 'quwork state key: healthy');
    check(w.QuWorkAccounts.checkinLabel('claimed') === '已签到' && w.QuWorkAccounts.checkinLabel('already_claimed') === '已签到',
          'checkin label: claimed/already_claimed');
    check(w.QuWorkAccounts.checkinLabel('claimable') === '待领取', 'checkin label: claimable');
    check(w.QuWorkAccounts.checkinLabel('wechat_required') === '需绑微信', 'checkin label: wechat_required');
    check(w.QuWorkAccounts.checkinLabel('not_claimable') === '不可领', 'checkin label: not_claimable');
    check(w.QuWorkAccounts.checkinLabel('exhausted') === '已领完', 'checkin label: exhausted');
    check(JSON.stringify(w.QuWorkAccounts.filteredAccounts(ov).map(function(a) { return a.uid; })) === JSON.stringify(['102', '101', '104', '103']),
          'quwork filter sorts by weight with disabled last');
    w.QuWorkAccounts.setFilters({query: 'beta', status: 'all', group: ''});
    check(JSON.stringify(w.QuWorkAccounts.filteredAccounts(ov).map(function(a) { return a.uid; })) === JSON.stringify(['102']),
          'quwork search matches nickname/note');
    w.QuWorkAccounts.setFilters({query: '', status: 'cooling', group: ''});
    check(JSON.stringify(w.QuWorkAccounts.filteredAccounts(ov).map(function(a) { return a.uid; })) === JSON.stringify(['102']),
          'quwork status filter cooling');
    w.QuWorkAccounts.setFilters({query: '', status: 'error', group: ''});
    check(JSON.stringify(w.QuWorkAccounts.filteredAccounts(ov).map(function(a) { return a.uid; })) === JSON.stringify(['104']),
          'quwork status filter error');
    w.QuWorkAccounts.setFilters({query: '', status: 'all', group: 'G1'});
    check(JSON.stringify(w.QuWorkAccounts.filteredAccounts(ov).map(function(a) { return a.uid; })) === JSON.stringify(['102', '101']),
          'quwork group filter');
    w.QuWorkAccounts.setFilters({query: '', status: 'all', group: ''});
    check(JSON.stringify(w.QuWorkAccounts.scopeUids().uids) === JSON.stringify(['102', '101', '104']),
          'quwork scope without selection is filtered enabled accounts');
    w.QuWorkAccounts.toggleSelection({dataset: {uid: '103'}, checked: true});
    check(JSON.stringify(w.QuWorkAccounts.scopeUids().uids) === JSON.stringify(['103']),
          'quwork scope uses ticked account even when disabled');
    w.QuWorkAccounts.clearSelection();
    check(JSON.stringify(w.QuWorkAccounts.scopeUids().uids) === JSON.stringify(['102', '101', '104']),
          'quwork clear selection restores filtered enabled scope');
  }

  // 2) 渲染：共享表、13 列 data-label、行内编辑、用量/签到映射
  {
    const ov = quworkOverviewFixture();
    const p = makeQuworkPanel(ov);
    const w = p.w;
    Object.assign(w.QuWorkAccounts.usageByAccount(), {'102': {total_tokens: 1234, requests: 5}, '101': {total_tokens: 0, requests: 0}});
    Object.assign(w.QuWorkAccounts.usageToday(), {'102': {total_tokens: 100, requests: 2}});
    w.QuWorkAccounts.render(ov);
    const out = p.els.quworkAccounts.innerHTML || '';
    check(out.includes('id="quworkAccountsTable"') && out.includes('class="data-cards account-cards"'),
          'renderQuworkAccounts emits the shared account-cards table');
    ['账号', '分组', '禁用模型', '备注', '状态', '签到', '出口', '权重', '保留积分', '积分', '总用量', '今日用量', '操作'].forEach(function(h) {
      check(out.includes('>' + h + '</th>'), 'rendered quwork header missing ' + h);
    });
    ['账号', '分组', '禁用模型', '备注', '状态', '签到', '出口', '权重', '保留积分', '积分', '总用量', '今日用量'].forEach(function(label) {
      check(out.includes('data-label="' + label + '"'), 'rendered quwork cell missing data-label ' + label);
    });
    check(out.includes('class="quwork-sel"') && out.includes('id="quworkSelAll"'),
          'quwork rows have multi-select checkboxes and select-all');
    check(out.includes('QuWorkAccounts.toggleSelection(this)') && out.includes('QuWorkAccounts.toggleSelAll(this)'),
          'quwork selection handlers are wired');
    check(out.includes('QuWorkAccounts.setProxy') && out.includes('QuWorkAccounts.setWeight') && out.includes('QuWorkAccounts.setReserve') &&
          out.includes('QuWorkAccounts.editGroup') && out.includes('QuWorkAccounts.editNote') && out.includes('QuWorkAccounts.editDisabledModels'),
          'quwork rows lack inline edit hooks');
    check(out.includes('1234') && out.includes('100') && out.includes('<b>0</b>') && out.includes('次'),
          'quwork usage by-account/today values (including zero) are rendered');
    check(out.includes('今日可领') && out.includes('需先绑定微信'), 'checkin message is rendered in the row');
    check(out.includes('待领取') && out.includes('需绑微信') && out.includes('已签到'),
          'checkin status labels are rendered');
    check(out.includes('冷却中') && out.includes('已停用') && out.includes('有错误') && out.includes('可用'),
          'status labels cover cooling/disabled/error/healthy');
    check(out.includes('并发 1/5'), 'status cell shows active/max concurrency');
    check(out.includes('a2OpenRowMenu') && out.includes("'quwork'"), 'row more menu uses the shared a2 menu for quwork');
    check(out.includes("QuWorkAccounts.accountAction('delete'") || out.includes("QuWorkAccounts.accountAction(&#39;delete"),
          'row has delete action with confirmation path');
    check(out.includes('acct-group-row') === false, 'flat mode must not render group headers');
    w.QuWorkAccounts.toggleGroupView();
    const grouped = p.els.quworkAccounts.innerHTML || '';
    check(grouped.includes('acct-group-row') && grouped.includes('G1') && grouped.includes('未分组'),
          'group view renders group headers incl. ungrouped');
    w.QuWorkAccounts.toggleGroupView();
  }

  // 3) 全员探测：POST /quwork/accounts/probe {uids} + 逐项状态摘要 + pending 释放
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/quwork/accounts/probe': {ok: true, total: 3, results: [
        {uid: '102', ok: false, status: 'claimable', message: '今日可领'},
        {uid: '101', ok: true, status: 'already_claimed', message: '今日已签到'},
        {uid: '104', ok: false, status: 'wechat_required', message: '需先绑定微信'}
      ]}
    }});
    const btn = {disabled: false};
    await p.w.QuWorkAccounts.probeAll(btn);
    const calls = p.posts().filter(function(c) { return c.url === '/quwork/accounts/probe'; });
    check(calls.length === 1 && JSON.stringify(calls[0].body) === JSON.stringify({uids: ['102', '101', '104']}),
          'probe posts {uids: filtered enabled} once');
    const sum = p.summary();
    check(sum.includes('待领取') && sum.includes('已签到') && sum.includes('需绑微信'),
          'probe summary lists per-item result labels: ' + sum);
    check(sum.includes('Beta') && sum.includes('Alpha'), 'probe summary names each account');
    check(p.toasts.length >= 1, 'probe shows a toast');
    check(btn.disabled === false, 'probe releases the button');
    check(p.calls.some(function(c) { return c.url === '/quwork/overview'; }), 'probe refreshes overview');
  }

  // 4) 全员签到：POST /quwork/accounts/checkin {uids} + claimed/points/已领完 摘要
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/quwork/accounts/checkin': {ok: true, checked: 1, total: 3, results: [
        {uid: '102', ok: true, status: 'claimed', points: 100, message: '签到成功 +100 积分', checked_at: '2026-12-23T08:30:00'},
        {uid: '101', ok: true, status: 'already_claimed', message: '今日已签到'},
        {uid: '104', ok: false, status: 'not_claimable', message: '今日已领完'}
      ]}
    }});
    const btn = {disabled: false};
    await p.w.QuWorkAccounts.checkinAll(btn);
    const calls = p.posts().filter(function(c) { return c.url === '/quwork/accounts/checkin'; });
    check(calls.length === 1 && JSON.stringify(calls[0].body) === JSON.stringify({uids: ['102', '101', '104']}),
          'checkin posts {uids: filtered enabled} once');
    const sum = p.summary();
    check(sum.includes('已签到') && sum.includes('+100') && sum.includes('已领完'),
          'checkin summary lists claimed points and 已领完: ' + sum);
    check(btn.disabled === false && p.toasts.length >= 1, 'checkin releases button and shows toast');
  }

  // 5) 刷新积分：POST /quwork/credits/refresh {uids}；单行也必须走 refresh+uids，不能再读明细接口
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/quwork/credits/refresh': function(body) {
        if (body && Array.isArray(body.uids) && body.uids.length === 1) return {ok: true, refreshed: body.uids.slice(), errors: []};
        return {ok: false, refreshed: ['102', '101'], errors: [{uid: '104', error: '余额接口 500'}]};
      }
    }});
    const btn = {disabled: false};
    await p.w.QuWorkAccounts.refreshCredits(btn);
    const calls = p.posts().filter(function(c) { return c.url === '/quwork/credits/refresh'; });
    check(calls.length === 1 && JSON.stringify(calls[0].body) === JSON.stringify({uids: ['102', '101', '104']}),
          'bulk credits refresh sends filtered enabled uids');
    check(p.summary().includes('余额接口 500'), 'credits summary surfaces the failed uid error: ' + p.summary());
    check(p.posts().every(function(c) { return c.url !== '/quwork/accounts/credits'; }),
          'credits refresh never calls the read-only /accounts/credits detail route');
    check(btn.disabled === false, 'credits refresh releases the button');
    await p.w.QuWorkAccounts.accountAction('credits', '101', null, {disabled: false});
    const last = p.posts().filter(function(c) { return c.url === '/quwork/credits/refresh'; }).pop();
    check(last && JSON.stringify(last.body) === JSON.stringify({uids: ['101']}),
          'single-row refresh sends {uids:[uid]} to /quwork/credits/refresh');
    check(p.posts().every(function(c) { return c.url !== '/quwork/accounts/credits'; }),
          'single-row refresh must not call /quwork/accounts/credits');
  }

  // 6) 测试逐个 uid + 保活 uids + 清冷却逐个 uid + 摘要
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/quwork/accounts/test': function(body) {
        return body.uid === '102' ? {ok: false, message: 'HTTP 401 凭证失效'} : {ok: true, message: '连接正常', credits: 10};
      },
      '/quwork/keepalive': {ok: true, refreshed: 2},
      '/quwork/accounts/clear-cooldown': {ok: true}
    }});
    await p.w.QuWorkAccounts.testAll({disabled: false});
    const tcalls = p.posts().filter(function(c) { return c.url === '/quwork/accounts/test'; });
    check(tcalls.length === 3 && tcalls.map(function(c) { return c.body.uid; }).sort().join(',') === '101,102,104',
          'test-all posts /quwork/accounts/test once per uid');
    check(p.summary().includes('成功') && p.summary().includes('HTTP 401 凭证失效'),
          'test-all summary includes success and failure details: ' + p.summary());
    await p.w.QuWorkAccounts.keepalive({disabled: false});
    const kc = p.posts().filter(function(c) { return c.url === '/quwork/keepalive'; }).pop();
    check(kc && JSON.stringify(kc.body) === JSON.stringify({uids: ['102', '101', '104']}),
          'keepalive sends filtered enabled uids');
    check(p.summary().includes('2'), 'keepalive summary reports refreshed count');
    await p.w.QuWorkAccounts.clearCooldownAll({disabled: false});
    const ccs = p.posts().filter(function(c) { return c.url === '/quwork/accounts/clear-cooldown'; });
    check(ccs.length === 3 && ccs.map(function(c) { return c.body.uid; }).sort().join(',') === '101,102,104',
          'clear-cooldown iterates per uid over filtered enabled scope');
    check(p.summary().includes('已清') || p.summary().includes('成功'),
          'clear-cooldown gives an itemized summary');
  }

  // 7) 单行动作：probe / checkin / test / tasks / 清冷却 / delete / 字段持久化
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/quwork/accounts/probe': {ok: true, total: 1, results: [{uid: '101', ok: false, status: 'claimable', message: '今日可领'}]},
      '/quwork/accounts/checkin': {ok: true, checked: 0, total: 1, results: [{uid: '101', ok: false, status: 'claimable', message: '今日可领'}]},
      '/quwork/accounts/test': {ok: true, message: '连接正常', credits: 10},
      '/quwork/accounts/clear-cooldown': {ok: true},
      '/quwork/accounts/tasks': {ok: true},
      '/quwork/accounts/delete': {ok: true},
      '/quwork/accounts/proxy-slot': {ok: true, uid: '101', proxy_slot: 'slot-a'},
      '/quwork/accounts/weight': {ok: true},
      '/quwork/accounts/reserve-credits': {ok: true},
      '/quwork/accounts/group': {ok: true},
      '/quwork/accounts/note': {ok: true}
    }});
    const w = p.w;
    await w.QuWorkAccounts.accountAction('probe', '101', null, {disabled: false});
    let c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/probe'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101'}), 'row probe sends {uid}');
    check(p.summary().includes('待领取'), 'row probe summary shows 待领取');
    await w.QuWorkAccounts.accountAction('checkin', '101', null, {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/checkin'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101'}), 'row checkin sends {uid}');
    await w.QuWorkAccounts.accountAction('test', '101', null, {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/test'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101'}), 'row test sends {uid}');
    check(p.summary().includes('连接正常') || p.toasts.some(function(t) { return t.m.includes('连接正常'); }),
          'row test feedback includes the result message');
    await w.QuWorkAccounts.accountAction('tasks', '101', false, {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/tasks'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101', enabled: false}), 'row tasks toggles enabled flag');
    await w.QuWorkAccounts.accountAction('clear-cooldown', '101', null, {disabled: false});
    check(p.posts().some(function(x) { return x.url === '/quwork/accounts/clear-cooldown' && x.body.uid === '101'; }),
          'row clear-cooldown sends {uid}');
    await w.QuWorkAccounts.accountAction('delete', '103', null, {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/delete'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '103'}), 'row delete posts after confirmation gate');
    await w.QuWorkAccounts.setProxy('101', 'slot-a', {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/proxy-slot'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101', slot_id: 'slot-a'}),
          'proxy-slot persists via POST /quwork/accounts/proxy-slot');
    await w.QuWorkAccounts.setWeight('101', '4', {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/weight'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101', weight: 4}), 'weight persists as a number');
    await w.QuWorkAccounts.setReserve('101', '15', {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/reserve-credits'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101', reserve_credits: 15}),
          'reserve credits persists via POST /quwork/accounts/reserve-credits');
    await w.QuWorkAccounts.accountAction('group', '101', 'G9', {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/group'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101', group: 'G9'}), 'group edit persists');
    await w.QuWorkAccounts.accountAction('note', '101', 'hello', {disabled: false});
    c = p.posts().filter(function(x) { return x.url === '/quwork/accounts/note'; }).pop();
    check(c && JSON.stringify(c.body) === JSON.stringify({uid: '101', note: 'hello'}), 'note edit persists');
  }

  // 8) 空列表/无可用范围：不调用后端，给出可见提示，不抛异常
  {
    const p = makeQuworkPanel({ok: true, enabled: true, accounts: []});
    await p.w.QuWorkAccounts.probeAll({disabled: false});
    check(p.posts().length === 0, 'probe with empty scope must not call the backend');
    check(p.summary().length > 0 || p.toasts.length > 0, 'probe with empty scope gives visible feedback');
    p.w.QuWorkAccounts.render({ok: true, enabled: true, accounts: []});
    check((p.els.quworkAccounts.innerHTML || '').includes('还没有 QuWork 账号'), 'empty overview renders an empty-state message');
  }

  // 9) 使用明细：上游同款类型/日期/页大小/页码控件与真实流水表
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/quwork/accounts/credits': function(body) {
        const base = {
          ok: true, uid: '101', nickname: 'Alpha', credits: 12.5,
          detail: {total: 12.5, limited: 2, permanent: 10.5, active_subscription: null},
          credit_at: 1798162000, usage_at: 1798162000
        };
        if (body && body.type === 1) {
          return Object.assign({}, base, {usage: {items: [
            {id: 2, created_at: 1798128118, type: 1, type_label: '充值', points: 100,
             model_name: '', direction: 'grant'}
          ], total: 1, page: 1, page_size: body.page_size || 10, has_more: false, type: 1}});
        }
        if (body && body.page === 2) {
          return Object.assign({}, base, {usage: {items: [
            {id: 1, created_at: 1798041711, type: 2, type_label: '消费', points: -0.5,
             model_name: 'glm-5.3-flash', direction: 'consume'}
          ], total: 3, page: 2, page_size: body.page_size || 10, has_more: false, type: 0}});
        }
        return Object.assign({}, base, {usage: {items: [
          {id: 3, created_at: 1798161954, type: 2, type_label: '消费', points: -0.23,
           model_name: 'deepseek-flash', direction: 'consume'},
          {id: 2, created_at: 1798128118, type: 1, type_label: '充值', points: 100,
           model_name: '', direction: 'grant'}
        ], total: 3, page: 1, page_size: body.page_size || 10, has_more: true, type: 0}});
      }
    }});
    await p.w.QuWorkAccounts.creditsDetail('101');
    let body = p.els.quworkCreditsBody.innerHTML || '';
    let first = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    check(body.includes('使用明细') && body.includes('消费') && body.includes('deepseek-flash') &&
          body.includes('-0.23') && body.includes('充值') && body.includes('100') &&
          body.includes('共 3 条数据') && body.includes('10 条/页') &&
          body.includes('今天') && body.includes('7天') && body.includes('30天') &&
          body.includes('qwUsageStartDate') && body.includes('qwUsageEndDate'),
          'usage detail renders upstream-like controls and real rows: ' + body.slice(0, 400));
    check(first.body.uid === '101' && first.body.refresh === true &&
          first.body.type === 0 && first.body.page === 1 && first.body.page_size === 10 &&
          first.body.start_timestamp > 0 && first.body.end_timestamp > first.body.start_timestamp,
          'credit detail opens with uid, refresh and default 30-day range');
    p.w.QuWorkAccounts.creditsUsageType('1');
    await new Promise(function(resolve) { setTimeout(resolve, 0); });
    let last = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    body = p.els.quworkCreditsBody.innerHTML || '';
    check(last.body.type === 1 && last.body.page === 1 && body.includes('充值') &&
          !body.includes('deepseek-flash'), 'usage type filter sends type=1 and shows recharge rows');
    p.w.QuWorkAccounts.creditsUsageRange('7d');
    await new Promise(function(resolve) { setTimeout(resolve, 0); });
    last = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    check(last.body.start_timestamp > 0 && last.body.end_timestamp > last.body.start_timestamp,
          'usage date-range preset sends start/end timestamps');
    p.w.QuWorkAccounts.creditsUsageType('0');
    await new Promise(function(resolve) { setTimeout(resolve, 0); });
    p.w.QuWorkAccounts.creditsUsagePageSize('20');
    await new Promise(function(resolve) { setTimeout(resolve, 0); });
    last = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    check(last.body.page_size === 20 && (p.els.quworkCreditsBody.innerHTML || '').includes('20 条/页'),
          'usage page-size selector sends page_size=20 and reflects it');
    p.w.QuWorkAccounts.creditsUsagePage(1);
    await new Promise(function(resolve) { setTimeout(resolve, 0); });
    last = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    body = p.els.quworkCreditsBody.innerHTML || '';
    check(last.body.page === 2 && body.includes('glm-5.3-flash') && body.includes('-0.5'),
          'usage pagination sends page=2 and shows the next page');
    p.w.QuWorkAccounts.creditsUsageDate('start', '2026-12-01');
    await new Promise(function(resolve) { setTimeout(resolve, 0); });
    last = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    check(last.body.start_timestamp > 0 &&
          (p.els.quworkCreditsBody.innerHTML || '').includes('value="2026-12-01"'),
          'usage custom start date updates the date input and query');
    await p.w.QuWorkAccounts.creditsDetail('101', true);
    last = p.posts().filter(function(c) { return c.url === '/quwork/accounts/credits'; }).pop();
    check(last && last.body.refresh === true && last.body.uid === '101',
          'credit detail refresh sends {uid, refresh:true}');
  }

  // 10) 出口开关只剩设置页 #setQuworkEnabled：保存请求带上正确的 quwork.enabled
  {
    const p = makeQuworkPanel(quworkOverviewFixture(), {post: {
      '/settings/save': function(body) {
        return {ok: true, quwork: Object.assign({}, body && body.quwork)};
      }
    }});
    const enabledBox = p.doc.getElementById('setQuworkEnabled');
    check(Boolean(enabledBox) && typeof p.w.QuWorkAccounts.setEnabled !== 'function',
          'settings exit switch exists while QuWorkAccounts.setEnabled is gone');
    enabledBox.checked = true;
    await p.w.QuWorkAccounts.saveSettings({disabled: false});
    let saveCall = p.posts().filter(function(c) { return c.url === '/settings/save'; }).pop();
    check(saveCall && saveCall.body && saveCall.body.quwork &&
          saveCall.body.quwork.enabled === true,
          'settings save sends quwork.enabled=true when checked: ' +
          JSON.stringify(saveCall && saveCall.body && saveCall.body.quwork));
    enabledBox.checked = false;
    await p.w.QuWorkAccounts.saveSettings({disabled: false});
    saveCall = p.posts().filter(function(c) { return c.url === '/settings/save'; }).pop();
    check(saveCall && saveCall.body && saveCall.body.quwork &&
          saveCall.body.quwork.enabled === false,
          'settings save sends quwork.enabled=false when unchecked: ' +
          JSON.stringify(saveCall && saveCall.body && saveCall.body.quwork));
    check(!html.includes('quworkEnabledToggle') && !html.includes('QuWorkAccounts.setEnabled'),
          'account-section markup has no remaining exit toggle or handler');
  }

  console.log('quwork dashboard UI assertions passed (' + checks + ' checks)');
})().catch(function(e) {
  console.error(e && e.stack ? e.stack : e);
  process.exitCode = 1;
});
