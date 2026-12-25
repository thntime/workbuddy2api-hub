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
assert(html.includes('id="taskOutletPages"'), '缺少三出口页容器');
assert(/id="workbuddyActivitySection"[^>]*hidden/.test(html), '旧统一记录区应保持隐藏兼容壳');
assert(html.includes('tasksPage.insertBefore(schedSection, taskTabsEl.nextSibling)'),
  '调度器没有排在新页签之后');
assert(!/makeTabs\('nextTaskRealmFilter'/.test(html), '旧筛选器仍会被动态创建');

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
  fetch: function(url){
    return Promise.resolve({ok: true, status: 200, json: function(){
      if(String(url) === '/settings') return Promise.resolve({});
      return Promise.resolve({});
    }});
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

console.log('PASS=18 FAIL=0');
