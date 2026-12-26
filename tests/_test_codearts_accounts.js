/* CodeArts 账号表与启停/删除/签到操作。
 *
 * Run with Node: node tests/_test_codearts_accounts.js
 */
'use strict';
const assert = require('assert');
const {dashboardHtml, dashboardScript} = require('./_dashboard_source.js');
const dom = require('./_dom_stub.js');

const html = dashboardHtml();
const script = dashboardScript();

assert.ok(html.includes('id="codeartsAccounts"'), '缺少 CodeArts 账号表');
assert.ok(html.includes('id="chooseCodeartsCols"') && script.includes('wb.codearts.hiddenColumns'),
  'CodeArts 账号区缺少显示列控件');
assert.ok(script.includes('cc-chip-row') && script.includes('cc-uid'),
  'CodeArts 账号行缺少备注 chip 或单行 UID 样式');
assert.ok(/renderCodeartsAccounts/.test(script), '缺少账号表渲染函数');
assert.ok(/codeartsSlotSelectHtml/.test(script), '缺少 CodeArts 出口选择器');
assert.ok(script.includes('/codearts/accounts/proxy'), '缺少出口绑定端点');
assert.ok(script.includes("codeartsAccountAction(\\'delete\\'"),
          '缺少删除操作入口');
assert.ok(/confirm\("删除 CodeArts 账号/.test(script), '删除应有二次确认');

let POSTS = [];
let GETS = [];
dom.installDom({
  confirm: () => true,
  fetch: (url, opts) => {
    const body = opts && opts.body ? JSON.parse(String(opts.body)) : {};
    if (opts && opts.method === 'POST') POSTS.push({url: String(url), body});
    if (!opts || !opts.method || opts.method === 'GET') GETS.push(String(url));
    let payload = {ok: true, message: '已删除 u1', online: true,
                   stats: {total: 2, healthy: 1}, accounts: [], models: []};
    if (String(url).indexOf('/codearts/overview') >= 0) {
      payload = {ok: true, stats: {total: 1, healthy: 1}, models: [], accounts: [
        {uid: 'u-usage', nickname: '用量账号', disabled: false, cooling: false,
         proxy_slot: '', note: '', tasks_enabled: true, token_remaining: '1h0m0s',
         expires_at: '', active_concurrent: 0, max_concurrent: 5, checkin: null},
      ]};
    } else if (String(url).indexOf('/usage/by-account') >= 0) {
      payload = {accounts: [{account: 'u-usage', total_tokens: 4321, requests: 7, cached_tokens: 123}],
                 today: {'u-usage': {total_tokens: 88, requests: 2, cached_tokens: 5}}};
    }
    return Promise.resolve({
      status: 200, ok: true,
      json: () => Promise.resolve(payload),
      text: () => Promise.resolve(JSON.stringify(payload)),
    });
  },
});

const realLog = console.log;
console.log = () => {};
let api;
try {
  api = new Function(script + `
    window.updateUI = function(){};
    return {renderCodeartsAccounts: renderCodeartsAccounts,
            codeartsAccountAction: codeartsAccountAction,
            codeartsCheckinAll: codeartsCheckinAll,
            codeartsSetProxy: codeartsSetProxy,
            codeartsSetReserve: codeartsSetReserve,
            refreshCodeartsCredits: refreshCodeartsCredits,
            loadCodeartsOverview: loadCodeartsOverview,
            setUsage: function(all, today){ USAGE_BY_ACCOUNT = all; USAGE_TODAY_BY_ACCOUNT = today; },
            setSlots: function(v){ PROXY_SLOTS = v; }};
  `)();
} catch (e) {
  console.log = realLog;
  console.error('脚本求值失败:', e.message);
  process.exit(1);
}
console.log = realLog;

const box = document.getElementById('codeartsAccounts');
api.setSlots([{id: 'slot-1', name: '美国 住宅', url: 'http://p:1',
               enabled: true}]);
api.renderCodeartsAccounts({
  stats: {total: 2, healthy: 1},
  accounts: [
    {uid: 'u1', nickname: '账号一', disabled: false, cooling: false,
     proxy_slot: 'slot-1', note: '备注一', tasks_enabled: true,
     token_remaining: '1h0m0s', expires_at: '2026-10-31T12:00:00+08:00',
     active_concurrent: 0, max_concurrent: 5, checkin: {ok: true}},
    {uid: 'u2', nickname: '账号二', disabled: true, cooling: false,
     reason: 'manual', token_remaining: '2h0m0s', expires_at: '',
     active_concurrent: 0, max_concurrent: 5, checkin: null},
  ],
});
assert.ok(box.innerHTML.includes('账号一'), '应渲染昵称');
assert.ok(box.innerHTML.includes('账号二'), '应渲染第二个账号');
assert.ok(box.innerHTML.includes('已停用'), '停用账号应显示状态');
assert.ok(box.innerHTML.includes('已签到'), '签到状态应显示');
assert.ok(box.innerHTML.includes("codeartsAccountAction('enable','u2')"),
  '停用账号应显示启用按钮');
assert.ok(box.innerHTML.includes("codeartsAccountAction('disable','u1')"),
  '正常账号应显示停用按钮');
assert.ok(box.innerHTML.includes("codeartsRelogin('u1')"),
  '应显示重新登录按钮');
assert.ok(box.innerHTML.includes("codeartsAccountAction('test','u1')"),
  '应显示单账号测试按钮');
assert.ok(box.innerHTML.includes("codeartsAccountAction('tasks','u1',false)"),
  '应显示任务开关按钮');
assert.ok(box.innerHTML.includes("codeartsEditNote('u1')"),
  '应显示备注按钮');
assert.ok(box.innerHTML.includes("codeartsAccountAction('delete','u1')"),
  '应显示删除按钮');
assert.ok(box.innerHTML.includes('备注一'), '账号表应显示备注');
assert.ok(box.innerHTML.includes('codeartsSetProxy'), '应显示出口选择器');
assert.ok(box.innerHTML.includes('slot-1'), '出口选择器应包含已绑定槽位');
assert.ok(box.innerHTML.includes('美国 住宅'), '出口选择器应显示槽位名称');

// 总用量 / 今日用量两列：数据来自 /usage/by-account，按账号 UID 取值。
assert.ok(box.innerHTML.includes('data-label="总用量"'), 'CodeArts 账号表缺少总用量列');
assert.ok(box.innerHTML.includes('data-label="今日用量"'), 'CodeArts 账号表缺少今日用量列');
api.setUsage(
  {u1: {account: 'u1', requests: 3, total_tokens: 12345, cached_tokens: 1000}},
  {u1: {requests: 1, total_tokens: 678, cached_tokens: 2}},
);
api.renderCodeartsAccounts({
  stats: {total: 2, healthy: 1},
  accounts: [
    {uid: 'u1', nickname: '账号一', disabled: false, cooling: false,
     proxy_slot: 'slot-1', note: '备注一', tasks_enabled: true,
     token_remaining: '1h0m0s', expires_at: '', active_concurrent: 0,
     max_concurrent: 5, checkin: null},
    {uid: 'u2', nickname: '账号二', disabled: true, cooling: false,
     reason: 'manual', token_remaining: '2h0m0s', expires_at: '',
     active_concurrent: 0, max_concurrent: 5, checkin: null},
  ],
});
const usageRows = box.innerHTML.split('<tr');
const usageRow1 = usageRows.find(r => r.includes('账号一')) || '';
const usageRow2 = usageRows.find(r => r.includes('账号二')) || '';
assert.ok(usageRow1.includes('data-sort="12345"'), '账号一应显示总用量 12345');
assert.ok(usageRow1.includes('data-sort="678"'), '账号一应显示今日用量 678');
assert.ok(usageRow1.includes('data-tip="总请求 3 次 · 总 Token 12,345 · 总缓存 1,000"'),
  '总用量悬浮应带请求数/Token/缓存');
assert.ok(usageRow1.includes('data-tip="今日请求 1 次 · 今日 Token 678 · 今日缓存 2"'),
  '今日用量悬浮应带请求数/Token/缓存');
assert.ok(usageRow2.includes('acct-usage-empty'), '无用量账号应显示 —');
assert.ok(!usageRow2.includes('data-sort="12345"'), '用量不能串到别的账号');

// 保留积分列：可编辑单账号覆盖 reserve_credits；留空 placeholder 继承设置里
// 解析出的生效值 reserve_limit，0 显示「不保留」。
const reserveAccount = function(uid, name, limit, override){
  const account = {uid: uid, nickname: name, disabled: false, cooling: false, proxy_slot: '',
          note: '', tasks_enabled: true, token_remaining: '1h0m0s', expires_at: '',
          active_concurrent: 0, max_concurrent: 5, checkin: null, reserve_limit: limit};
  if(override !== undefined) account.reserve_credits = override;
  return account;
};
api.renderCodeartsAccounts({stats: {total: 2, healthy: 2},
  accounts: [reserveAccount('u-res-77', '保留77', 77), reserveAccount('u-res-0', '保留0', 0)]});
assert.ok(box.innerHTML.includes('<th style="text-align:center">保留积分</th>'),
  'CodeArts 账号表应有保留积分表头');
const reserveRows = box.innerHTML.split('<tr');
const reserveRow77 = reserveRows.find(r => r.includes('保留77')) || '';
const reserveRow0 = reserveRows.find(r => r.includes('保留0')) || '';
assert.ok(reserveRow77.includes('data-label="保留积分"'), 'CodeArts 账号行应有保留积分列');
assert.ok(reserveRow77.includes('data-sort="77"') && reserveRow77.includes('placeholder="77"'),
  '留空时应显示继承的保留积分 77（placeholder）');
assert.ok(reserveRow77.includes('class="acct-reserve-input"') && reserveRow77.includes('value=""'),
  '保留积分列应是留空的数字输入框');
assert.ok(reserveRow77.includes('onchange="codeartsSetReserve(&quot;u-res-77&quot;'),
  '保留积分输入框应调用 codeartsSetReserve');
assert.ok(!reserveRow77.includes('placeholder="不保留"'), '77 时不应显示不保留');
assert.ok(reserveRow0.includes('data-sort="0"') && reserveRow0.includes('placeholder="不保留"'),
  '保留积分为 0 应显示不保留');
api.renderCodeartsAccounts({stats: {total: 1, healthy: 1},
  accounts: [reserveAccount('u-res-88', '保留88', 88)]});
assert.ok(box.innerHTML.includes('placeholder="88"'), '设置里的保留积分改成 88 后，再渲染应显示 88');
api.renderCodeartsAccounts({stats: {total: 3, healthy: 3}, accounts: [
  reserveAccount('u-res-override', '覆盖20', 77, 20),
  reserveAccount('u-res-explicit-zero', '覆盖0', 77, 0),
  reserveAccount('u-res-cleared', '已清空', 77, null),
]});
const overrideRows = box.innerHTML.split('<tr');
const overrideRow = overrideRows.find(r => r.includes('覆盖20')) || '';
const explicitZeroRow = overrideRows.find(r => r.includes('覆盖0')) || '';
const clearedRow = overrideRows.find(r => r.includes('已清空')) || '';
assert.ok(overrideRow.includes('value="20"') && overrideRow.includes('data-sort="20"'),
  '单账号覆盖 20 应优先于设置值 77，并作为排序值');
assert.ok(overrideRow.includes('placeholder=""'), '有单账号覆盖时 placeholder 应为空');
assert.ok(explicitZeroRow.includes('value="0"') && explicitZeroRow.includes('data-sort="0"')
  && explicitZeroRow.includes('placeholder=""'), '单账号显式 0 应优先并显示为 0');
assert.ok(clearedRow.includes('value=""') && clearedRow.includes('placeholder="77"')
  && clearedRow.includes('data-sort="77"'), '单账号覆盖为 null 时应回落继承 77');
assert.ok(/<label><input type="checkbox" value="6" checked><span>保留积分<\/span><\/label>/.test(html),
  'CodeArts 显示列选择器应有保留积分且默认勾选');
assert.ok(script.includes('wb.codearts.hiddenColumns.v2'),
  '插列后隐藏列偏好应换新存储键，避免旧列号藏错列');

// UID 来自服务端/上游，不能直接拼进 inline onclick 的 JS 字符串。HTML 转义
// 不处理单引号，所以这里必须用只允许安全字符的 id 形态。
api.renderCodeartsAccounts({
  stats: {total: 1, healthy: 1},
  accounts: [{uid: "x' onmouseover='alert(1)", nickname: 'evil',
              disabled: false, cooling: false, proxy_slot: '',
              token_remaining: '1h0m0s', expires_at: '',
              active_concurrent: 0, max_concurrent: 5, checkin: null}],
});
const evilHtml = box.innerHTML;
assert.ok(!/onclick="[^"]*x' onmouseover/.test(evilHtml),
  'UID 中的单引号不能进入 inline onclick 的 JS 字符串');
assert.ok(evilHtml.includes("codeartsAccountAction('delete','xonmouseoveralert1')"),
  'UID 应按安全字符集收敛后再拼进处理器');

(async () => {
  GETS = [];
  await api.loadCodeartsOverview(true);
  assert.ok(GETS.some(u => u.includes('/codearts/overview')),
    'CodeArts 刷新应拉 /codearts/overview');
  assert.ok(GETS.some(u => u.includes('/usage/by-account')),
    'CodeArts 刷新必须拉 /usage/by-account');
  assert.ok(box.innerHTML.includes('data-sort="4321"'), '直达 CodeArts 视图应显示总用量 4321');
  assert.ok(box.innerHTML.includes('data-sort="88"'), '直达 CodeArts 视图应显示今日用量 88');

  await api.codeartsAccountAction('delete', 'u1');
  const hit = POSTS.find(p => p.url.indexOf('/codearts/accounts/delete') >= 0);
  assert.ok(hit, '删除应 POST /codearts/accounts/delete');
  assert.equal(hit.body.uid, 'u1', '删除应带上 uid');

  POSTS = [];
  await api.codeartsSetProxy('u1', 'slot-1', null);
  const bind = POSTS.find(p => p.url.indexOf('/codearts/accounts/proxy') >= 0);
  assert.ok(bind, '出口绑定应 POST /codearts/accounts/proxy');
  assert.equal(bind.body.uid, 'u1', '出口绑定应带上 uid');
  assert.equal(bind.body.slot_id, 'slot-1', '出口绑定应带上 slot_id');

  POSTS = [];
  await api.codeartsAccountAction('tasks', 'u1', false);
  const tasks = POSTS.find(p => p.url.indexOf('/codearts/accounts/tasks') >= 0);
  assert.ok(tasks, '任务开关应 POST /codearts/accounts/tasks');
  assert.equal(tasks.body.enabled, false, '任务开关应带上 enabled');

  POSTS = [];
  await api.codeartsAccountAction('note', 'u1', 'hello');
  const note = POSTS.find(p => p.url.indexOf('/codearts/accounts/note') >= 0);
  assert.ok(note, '备注应 POST /codearts/accounts/note');
  assert.equal(note.body.note, 'hello', '备注应带上 note');

  POSTS = [];
  GETS = [];
  await api.codeartsSetReserve('u1', '15', null);
  const reserve = POSTS.find(p => p.url.indexOf('/codearts/accounts/reserve-credits') >= 0);
  assert.ok(reserve, '单账号保留积分应 POST /codearts/accounts/reserve-credits');
  assert.deepEqual(reserve.body, {uid: 'u1', reserve_credits: 15},
    '单账号保留积分应带上 uid 与数字值');
  assert.ok(GETS.some(u => u.includes('/codearts/overview')),
    '保存单账号保留积分后应重取 CodeArts overview');

  POSTS = [];
  await api.codeartsSetReserve('u1', '', null);
  const cleared = POSTS.find(p => p.url.indexOf('/codearts/accounts/reserve-credits') >= 0);
  assert.ok(cleared && cleared.body.reserve_credits === null,
    '留空应 POST reserve_credits:null 清除单账号覆盖');

  POSTS = [];
  await api.codeartsSetReserve('u1', '-5', null);
  assert.equal(POSTS.length, 0, '负数不应发请求（后端也拒绝）');

  POSTS = [];
  await api.codeartsAccountAction('test', 'u1');
  const tested = POSTS.find(p => p.url.indexOf('/codearts/accounts/test') >= 0);
  assert.ok(tested, '测试应 POST /codearts/accounts/test');
  assert.equal(tested.body.uid, 'u1', '测试应带上 uid');

  POSTS = [];
  await api.refreshCodeartsCredits(null);
  const credits = POSTS.find(p => p.url.indexOf('/codearts/credits/refresh') >= 0);
  assert.ok(credits, '刷新积分应 POST /codearts/credits/refresh');

  POSTS = [];
  await api.codeartsCheckinAll();
  const checkin = POSTS.find(p => p.url.indexOf('/codearts/accounts/checkin') >= 0);
  assert.ok(checkin, '全员签到应 POST /codearts/accounts/checkin');
  assert.deepEqual(checkin.body, {}, '全员签到不应带 uid');

  console.log('codearts account assertions passed');
})().catch(error => { console.log = realLog; console.error(error); process.exit(1); });
