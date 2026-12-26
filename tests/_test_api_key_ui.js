/* 静态 API Key 账号的看板接线。
 *
 * 后端字段已经有了（apiKey / credentialMask / source），这里钉住面板确实用上
 * 了它们，而且没有把这条入口塞进 OAuth 流程里：
 *
 *   1. 账号区有一个独立的「+ API Key」按钮，不是 OAuth「添加」的别名；
 *   2. 弹窗存在、字段 id 与提交函数对得上；
 *   3. 提交前在浏览器侧也校验前缀（省一次往返），提交到
 *      /accounts/add-api-key，成功后只重拉账号列表；
 *   4. 账号行给这类账号打 API Key 标签并隐藏签到/任务开关；
 *   5. 三语词典都有新增文案。
 *
 * Run with Node: node tests/_test_api_key_ui.js
 */
'use strict';

const assert = require('assert');
const {dashboardHtml} = require('./_dashboard_source.js');

const html = dashboardHtml();
let checks = 0;
function check(ok, msg){ assert.ok(ok, msg); checks += 1; }

// 1. 独立入口
check(html.includes('onclick="openApiKeyModal()"'), '账号区应有独立的 + API Key 按钮');
check(/openLoginModal\(\)">添加<\/button>\s*\n\s*<!--[\s\S]*?-->\s*\n\s*<button class="sec" onclick="openApiKeyModal\(\)">/.test(html),
      'API Key 按钮应紧跟在 OAuth 添加按钮之后');

// 2. 弹窗结构
for(const id of ['apiKeyModal', 'apiKeyInput', 'apiKeyNickname', 'apiKeyModalMsg', 'btnApiKeyCommit']){
  check(html.includes('id="' + id + '"'), '弹窗缺少 #' + id);
}
check(/id="apiKeyInput" type="password"/.test(html), 'Key 输入框应是 password 类型，不该明文上屏');

// 3. 提交逻辑
check(html.includes("postJSON('/accounts/add-api-key'"), '应提交到 /accounts/add-api-key');
check(/function commitApiKey\(btn\)/.test(html), '缺少 commitApiKey');
check(/\^\(ck_\|pt_\)/.test(html), '浏览器侧应先校验 ck_ / pt_ 前缀');
check(/closeApiKeyModal\(\);[\s\S]{0,400}await loadAccounts\(\);/.test(html),
      '成功后应关闭弹窗并重拉账号列表');
check(/if\(input\) input\.value = ''/.test(html), '关闭弹窗时应抹掉输入框里的 Key');

// 2b. 配置示例：可折叠（默认展开）、复制按钮置于折叠块外，含四种协议端点，Base URL 来自当前 origin
check(html.includes('id="apiKeyExamples"') && /<details[^>]+id="apiKeyExamples"/.test(html),
      'API Key 区应有可折叠的配置示例');
check(/<details[^>]+id="apiKeyExamples"[^>]*\bopen\b/.test(html),
      '配置示例应默认展开');
const examplesAt = html.indexOf('<details id="apiKeyExamples"');
const copyBaseAt = html.indexOf("copyApiKeyExample('base', this)");
const copyCurlAt = html.indexOf("copyApiKeyExample('curl', this)");
check(copyBaseAt >= 0 && copyBaseAt < examplesAt && copyCurlAt >= 0 && copyCurlAt < examplesAt,
      '复制 Base URL 和复制 cURL 按钮应位于配置示例折叠块之外');
for(const endpoint of ['GET /v1/models', 'POST /v1/chat/completions',
                       'POST /v1/responses', 'POST /v1/messages']){
  check(html.includes(endpoint), '配置示例缺少端点：' + endpoint);
}
check(/function apiKeyExampleText\(kind\)/.test(html), '缺少 apiKeyExampleText');
check(/location\.origin[\s\S]{0,80}'\/v1'/.test(html), 'Base URL 应由当前 origin 派生');
check(/Authorization: Bearer/.test(html), 'cURL 示例应展示 Bearer 鉴权');

// 4. 账号行
check(html.includes("a.apiKey"), '账号行应读 a.apiKey');
check(html.includes('a.credentialMask'), '悬停提示应显示脱敏凭证');
check(/a\.apiKey\s*\?\s*['"]<span class="dim"[^>]*>—<\/span>['"][\s\S]{0,200}toggleAccountTasks/.test(html),
      'API Key 账号不应渲染「任务开/关」开关（没有个人成长体系）');

// 5. 三语文案
const EN = {
  '添加 API Key 账号': 'Add an API Key account',
  '验证并添加': 'Verify and add',
  '备注名（可选）': 'Label (optional)',
  '请先填入 API Key': 'Enter the API key first',
};
for(const [zh, en] of Object.entries(EN)){
  const re = new RegExp("'" + zh.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + "': '" + en.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + "'");
  check(re.test(html), '英文词典缺少：' + zh);
}
// 繁体走字表转换，所以只要正文在、转换规则覆盖这些字即可；这里钉住按钮与
// 弹窗标题都能被 HANT_PHRASES 逐字转换（「API」是 ASCII，原样保留）。
check(html.includes("'添加 API Key 账号'"), '正文缺少弹窗标题');

// The key account picker must show notes, search them, and escape markup.
const pickerStart = html.indexOf('async function renderKeyPickers(i)');
const pickerEnd = html.indexOf('function toggleKeyModel(i, el)', pickerStart);
assert.ok(pickerStart >= 0 && pickerEnd > pickerStart);
const pickerList = {innerHTML: ''};
const fakeDocument = {getElementById: id => id === 'editKeyAccountList_0' ? pickerList : null};
const escapeHtml = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
const picker = new Function('API_KEY_ROWS', 'document', 'window', 'esc', 'updateKeyAccountSummary',
  html.slice(pickerStart, pickerEnd) + '\nreturn renderKeyPickers;')(
    [{accounts: ['uid-123']}], fakeDocument,
    {ACCOUNTS: [{uid: 'uid-123', nickname: 'Alice', note: '<VIP>', realm: 'cn'}],
     REALM_OPTIONS: ['intl', 'cn', 'codearts'],
     CODEARTS_OVERVIEW: {accounts: [
       {uid: 'ca-456', nickname: 'CodeArts Bob', note: '<CA>'},
     ]}},
    escapeHtml, () => {});
picker(0).then(() => {
  check(pickerList.innerHTML.includes('&lt;VIP>'), '备注应安全显示');
  check(pickerList.innerHTML.includes('data-search="alice · &lt;vip>'), '备注应进入搜索文本');
  check(pickerList.innerHTML.includes('value="uid-123" checked'), '选择仍以 UID 保存');
  check(pickerList.innerHTML.includes('value="ca-456"'), 'CodeArts 账号应出现在允许账号列表');
  check(pickerList.innerHTML.includes('CodeArts Bob'), 'CodeArts 账号应显示昵称');
  check(pickerList.innerHTML.includes('data-group="CodeArts"'), 'CodeArts 账号应可按组筛选');
}).catch(err => { console.error(err); process.exitCode = 1; });

// 6. 轮播顺序列表：竖排、序号 + 账号名 + 次要信息 + 图标操作按钮
check(html.includes('class="tw-api-rotation-list"'), '轮播账号列表应使用专用竖排样式容器');
const rotationCssStart = html.indexOf('#pageApi .tw-api-rotation-list{');
assert.ok(rotationCssStart >= 0, '缺少轮播列表竖排样式');
const rotationCss = html.slice(rotationCssStart, html.indexOf('</style>', rotationCssStart));
check(/flex-direction:column/.test(rotationCss), '轮播列表应强制竖排');
check(!/grid-template-columns/.test(rotationCss), '轮播列表不应再用多列网格');
const rotationStart = html.indexOf('function renderKeyRotationPicker(i, accounts){');
const rotationEnd = html.indexOf('function setKeyAccountMode(i, mode){', rotationStart);
assert.ok(rotationStart >= 0 && rotationEnd > rotationStart);
const rotationEls = {
  editKeyRotationSummary_0: {textContent: ''},
  editKeyRotationAdd_0: {innerHTML: ''},
  editKeyRotationList_0: {innerHTML: ''},
};
const rotationRow = {
  _accountOptions: [
    {uid: 'uid-aaaaaaaa', nickname: 'Alice', note: '主号', realm: 'intl'},
    {uid: 'uid-bbbbbbbb', nickname: 'Bob', realm: 'cn'},
  ],
  rotation_accounts: ['uid-aaaaaaaa', 'uid-bbbbbbbb'],
};
const renderRotation = new Function('API_KEY_ROWS', 'document', 'esc',
  html.slice(rotationStart, rotationEnd) + '\nreturn renderKeyRotationPicker;')(
    [rotationRow],
    {getElementById: id => rotationEls[id] || null},
    escapeHtml);
renderRotation(0, rotationRow._accountOptions);
const rotationHtml = rotationEls.editKeyRotationList_0.innerHTML;
check(rotationHtml.includes('<span class="tw-api-rotation-index">1.</span>'), '轮播列表序号应为普通竖排编号');
check(rotationHtml.includes('>↑</button>') && rotationHtml.includes('>↓</button>') && rotationHtml.includes('>×</button>'),
      '轮播列表操作按钮应使用图标');
check(!rotationHtml.includes('>上移</button>') && !rotationHtml.includes('>移除</button>'),
      '轮播列表不应再使用冗长文字按钮');
check(rotationHtml.includes('title="上移"') && rotationHtml.includes('title="移除"'),
      '图标按钮应保留悬停提示');

// 7. 固定出口的轮播 Key：添加账号下拉只列当前出口、且不在轮播名单里的账号。
rotationRow._accountOptions = [
  {uid: 'ca-11111111', nickname: 'CA 一', realm: 'codearts'},
  {uid: 'ca-22222222', nickname: 'CA 二', realm: 'codearts'},
  {uid: 'in-11111111', nickname: 'IN 一', realm: 'intl'},
  {uid: 'cn-11111111', nickname: 'CN 一', realm: 'cn'},
  {uid: 'rc-11111111', nickname: 'RC 一', realm: 'raccoon'},
  {uid: 'qw-11111111', nickname: 'QW 一', realm: 'quwork'},
];
rotationRow.rotation_accounts = ['ca-11111111'];
rotationRow.realm = 'codearts';
rotationEls.editKeyRealm_0 = {value: 'codearts'};
renderRotation(0, rotationRow._accountOptions);
const realmPick = rotationEls.editKeyRotationAdd_0.innerHTML;
check(realmPick.includes('value="ca-22222222"'), '当前出口未选的 CodeArts 账号应在下拉里');
for(const uid of ['in-11111111', 'cn-11111111', 'rc-11111111', 'qw-11111111']){
  check(!realmPick.includes('value="' + uid + '"'), '轮播下拉不应混入其它出口账号 ' + uid);
}
check(!realmPick.includes('value="ca-11111111"'), '已在轮播名单里的账号不应再出现在下拉');
check(html.includes('onchange="onKeyRealmChange('), '出口下拉应绑定 onchange 以即时刷新轮播下拉');
const realmHandlerStart = html.indexOf('function onKeyRealmChange(i){');
const realmHandlerEnd = html.indexOf('function setKeyAccountMode(i, mode){', realmHandlerStart);
assert.ok(realmHandlerStart >= 0 && realmHandlerEnd > realmHandlerStart, '缺少 onKeyRealmChange');
const onRealmChange = new Function('API_KEY_ROWS', 'renderKeyRotationPicker',
  html.slice(realmHandlerStart, realmHandlerEnd) + '\nreturn onKeyRealmChange;')(
    [rotationRow], renderRotation);
rotationEls.editKeyRealm_0.value = 'raccoon';   // 还没保存，row.realm 仍是 codearts
onRealmChange(0);
const raccoonPick = rotationEls.editKeyRotationAdd_0.innerHTML;
check(raccoonPick.includes('value="rc-11111111"'), '换到小浣熊出口后下拉应立刻变成小浣熊未选号');
check(!raccoonPick.includes('value="ca-22222222"'), '换出口后不能还留着旧出口账号');
rotationEls.editKeyRealm_0.value = '';          // 跟随面板：保持原样列全部未选号
onRealmChange(0);
const allPick = rotationEls.editKeyRotationAdd_0.innerHTML;
for(const uid of ['ca-22222222', 'in-11111111', 'cn-11111111', 'rc-11111111', 'qw-11111111']){
  check(allPick.includes('value="' + uid + '"'), '出口为空时下拉应保留全部未选账号 ' + uid);
}
check(!allPick.includes('value="ca-11111111"'), '出口为空时也不应列出已在轮播名单的账号');

console.log('OK ' + checks + ' checks');
