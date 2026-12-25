/* 任务与福利六出口页签的静态结构与切换行为。
 *
 * 这不是字符串搜索：脚本被真正执行，taskOutletSwitch 必须按出口把对应区块
 * 显示/隐藏，并同步 aria-selected。静态 HTML 部分再校验页签文字与顺序、
 * 旧「版本」筛选/旧自动化页签/旧统一记录区都不在页面里。
 */
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const {dashboardHtml} = require('./_dashboard_source.js');
const dom = require('./_dom_stub.js');

const ROOT = path.resolve(__dirname, '..');
const html = dashboardHtml();

// ---- 页签结构 ----
const navMatch = html.match(/<nav id="taskOutletTabs"[\s\S]*?<\/nav>/);
assert(navMatch, '任务与福利页签缺失');
const nav = navMatch[0];
const labels = [...nav.matchAll(/<button[^>]*>([^<]+)<\/button>/g)].map(function(m){ return m[1].trim(); });
assert.deepStrictEqual(labels, ['全部', '国际版', '国内版', 'CodeArts', '小浣熊', 'QuWork'],
  '页签文字或顺序不对: ' + labels.join(' / '));
assert(!/WorkBuddy/.test(nav), '任务页签不应再出现 WorkBuddy');
assert(!/id="automationOutletTabs"/.test(html), '旧的四按钮自动化页签仍在');
assert(!/id="nextTaskRealmFilter"/.test(html), '旧的「版本」筛选节点仍在');
assert(!/id="automationRecordsModal"/.test(html), '旧的运行记录弹层仍在');
assert(html.includes('id="taskOutletPages"'), '缺少三出口页容器');
assert(/id="workbuddyActivitySection"[^>]*hidden/.test(html), '旧统一记录区应保持隐藏兼容壳');
assert(html.includes('tasksPage.insertBefore(schedSection, taskTabsEl.nextSibling)'),
  '调度器没有排在新页签之后');
assert(!/makeTabs\('nextTaskRealmFilter'/.test(html), '旧筛选器仍会被动态创建');
const tasksPageStart = html.indexOf('<div id="pageTasks"');
const tasksPageEnd = html.indexOf('</div><!-- /pageTasks -->', tasksPageStart);
assert(tasksPageStart >= 0 && tasksPageEnd > tasksPageStart, '缺少 #pageTasks 容器');
assert(!html.slice(tasksPageStart, tasksPageEnd).includes('automationShowRecords('),
  '任务页仍有旧运行记录入口');

// ---- 切换行为（执行真实脚本）----
const make = dom.makeElement;
function block(realms){
  const el = make('section');
  el.setAttribute('data-task-outlet-block', realms);
  el.hidden = false;
  return el;
}
const blocks = {
  intl: block('intl'),
  cn: block('cn'),
  codearts: block('codearts'),
  raccoon: block('raccoon'),
  quwork: block('quwork')
};
const tabs = ['all', 'intl', 'cn', 'codearts', 'raccoon', 'quwork'].map(function(key){
  const btn = make('button');
  btn.setAttribute('data-task-outlet', key);
  btn.setAttribute('aria-selected', key === 'all' ? 'true' : 'false');
  return btn;
});
const mount = make('div');
mount.setAttribute('data-record-realm', 'intl');
let saveBody = null;
const settingsReply = {
  checkin_windows: {codearts: [[9, 0], [21, 30]]},
  checkin_stagger: {codearts: {delay_min: 1, delay_max: 2, jitter_minutes: 9}}
};
const reply = (payload) => Promise.resolve({ok: true, status: 200,
  json: () => Promise.resolve(payload), text: () => Promise.resolve(JSON.stringify(payload))});
const {window} = dom.installDom({
  querySelectorAll: {
    '#taskOutletTabs [data-task-outlet]': tabs,
    '#pageTasks [data-task-outlet-block]': Object.values(blocks),
    '.task-record-mount[data-record-realm]': []
  },
  querySelector: {
    '[data-record-realm="intl"]': mount,
    '[data-record-realm="cn"]': null,
    '[data-record-realm="codearts"]': null,
    '[data-record-realm="raccoon"]': null,
    '[data-record-realm="quwork"]': null
  },
  fetch: function(url, options){
    if(String(url) === '/settings/save'){
      saveBody = JSON.parse((options || {}).body || '{}');
      return reply(settingsReply);
    }
    if(String(url) === '/settings') return reply(settingsReply);
    return reply({});
  }
});
// 只加载页签模块，不跑 boot（boot 会生成三出口页面，需要完整 DOM）。
document.readyState = 'loading';
const code = fs.readFileSync(path.join(ROOT, 'frontend', 'web', 'automation-outlet-tabs.js'), 'utf8');
vm.runInThisContext(code, {filename: 'automation-outlet-tabs.js'});

assert.strictEqual(typeof window.taskOutletSwitch, 'function', 'taskOutletSwitch 未导出');
window.taskOutletSwitch('codearts');
assert.strictEqual(blocks.intl.hidden, true, 'CodeArts 页仍显示国际版区块');
assert.strictEqual(blocks.cn.hidden, true, 'CodeArts 页仍显示国内版区块');
assert.strictEqual(blocks.codearts.hidden, false, 'CodeArts 页未显示 CodeArts 区块');
assert.strictEqual(tabs[3].getAttribute('aria-selected'), 'true', 'CodeArts 页签未选中');

window.taskOutletSwitch('intl');
assert.strictEqual(blocks.intl.hidden, false, '国际版页未显示国际版区块');
assert.strictEqual(blocks.cn.hidden, true, '国际版页仍显示国内版区块');
assert.strictEqual(blocks.codearts.hidden, true, '国际版页仍显示 CodeArts 区块');

window.taskOutletSwitch('all');
Object.keys(blocks).forEach(function(key){
  assert.strictEqual(blocks[key].hidden, false, '全部页隐藏了 ' + key + ' 区块');
});
assert.strictEqual(tabs[0].getAttribute('aria-selected'), 'true', '全部页签未选中');

window.taskOutletSwitch('not-a-realm');
assert.strictEqual(tabs[0].getAttribute('aria-selected'), 'true', '非法出口应回落到全部');

(async function(){
  document.getElementById('autoCodeartsAutoCheckin').checked = true;
  document.getElementById('autoCodeartsWindowStart').value = '09:00';
  document.getElementById('autoCodeartsWindowEnd').value = '21:30';
  document.getElementById('autoCodeartsDelayMin').value = '1';
  document.getElementById('autoCodeartsDelayMax').value = '2';
  document.getElementById('autoCodeartsJitter').value = '9';
  await window.__automationSaveOutletImpl('codearts', null);
  assert(saveBody, '保存请求没有发出');
  assert.deepStrictEqual(saveBody.checkin_windows.codearts, {start: '09:00', end: '21:30'},
    '保存请求未带 CodeArts 随机窗口');
  assert.deepStrictEqual(saveBody.checkin_stagger.codearts,
    {delay_min: 1, delay_max: 2, jitter_minutes: 9}, '保存请求未带 CodeArts 延时/错峰');
  assert.strictEqual(String(document.getElementById('autoCodeartsWindowStart').value), '09:00', '重开/保存后窗口未回填');
  assert.strictEqual(String(document.getElementById('autoCodeartsDelayMin').value), '1', '重开/保存后延时未回填');
  assert.strictEqual(String(document.getElementById('autoCodeartsJitter').value), '9', '重开/保存后错峰未回填');
  console.log('PASS=24 FAIL=0');
})().catch(function(err){ console.error(err); process.exit(1); });
