/* The live activity stream stamps each row with the time the request ran.

   It used to print HH:MM:SS and nothing else, so 22:11 yesterday and 22:11
   today were the same string in the same column: scrolling the list gave no
   way to tell which rows were from this visit. Rows from other days now carry
   their month and day; today's rows stay time-only, because those are the ones
   being watched.

   These checks build their fixtures from the clock at run time, so the suite
   does not go stale tomorrow. They read the rendered <span class="t"> cells
   rather than counting them or the columns around them: what this feature owes
   the reader is the stamp on each row, and other markup in the list is free to
   change around it.
   Run with Node.
*/
const assert = require('assert');
const {dashboardScript, dashboardHtml} = require('./_dashboard_source.js');

const script = dashboardScript().replace(
  'window.wbaLoad = wbaTick;',
  'window.wbaLoad = wbaTick;\n'
  + '  window.__recentProbe = {loadRecent: loadRecent, recentStamp: recentStamp};');

// The analytics block is wrapped in an IIFE, so nothing inside it is reachable
// from a suite. The lines above hang the two functions being tested on window
// at the one place the block already exports something, which is the only seam
// that does not depend on how the block is laid out.
if (!script.includes('__recentProbe')) {
  throw new Error('dashboard.html no longer offers a place to expose loadRecent');
}

// One shared fake DOM for every dashboard suite: tests/_dom_stub.js. Elements
// are persistent per id, so the rendered list can be read back.
const dom = require('./_dom_stub.js');
let recentPayload;
let recentUrl;
const {window: domWindow} = dom.installDom({
  fetch: url => {
    let payload = {rows: [], total: 0, accounts: [], accounts_map: {}, slots: [], data: []};
    if(String(url).includes('/usage/recent')){
      recentUrl = String(url);
      payload = recentPayload;
    }
    return Promise.resolve({
      status: 200, ok: true,
      json: () => Promise.resolve(payload),
      text: () => Promise.resolve(JSON.stringify(payload)),
    });
  },
});
global.state = domWindow.state = {analytics: {accounts: []}};

const pad = v => String(v).padStart(2, '0');
const dayStamp = daysAgo => {
  const d = new Date(Date.now() - daysAgo * 86400000);
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
};

const ROWS = [
  {iso: dayStamp(0) + 'T01:46:17', model: 'deepseek-v4.1-flash',
   outcome: 'completed', total_tokens: 44, elapsed_ms: 1580, account: 'uid-1'},
  {iso: dayStamp(1) + 'T22:11:34', model: 'deepseek-v4.1-flash',
   outcome: 'completed', total_tokens: 95098, elapsed_ms: 2561, account: 'uid-1'},
  {iso: dayStamp(9) + 'T20:33:28', model: 'deepseek-v4.1-flash',
   outcome: 'failed', total_tokens: 0, elapsed_ms: 4066, account: 'uid-1'},
  {iso: '', model: 'deepseek-v4.1-flash', outcome: 'completed',
   total_tokens: 1, elapsed_ms: 100, account: 'uid-1'},
];

const api = new Function(script + `
  return window.__recentProbe;`)();

(async () => {
  recentPayload = {rows: ROWS, total: ROWS.length, page: 1, total_pages: 1, revision: 'r1'};
  await api.loadRecent();
  const list = dom.byId('recentList');
  const originalRows = list.children.slice();
  const rendered = originalRows.map(node => node.innerHTML).join('\n');
  let checks = 0;
  const check = (label, cond, extra) => {
    checks += 1;
    assert.ok(cond, label + (extra ? '  [' + extra + ']' : ''));
  };

  const stamps = [...rendered.matchAll(/<span class="t">([^<]*)<\/span>/g)]
        .map(m => m[1].trim());
  const rowOf = time => rendered.indexOf(time + '</span>') >= 0;

  check('every request gets a time cell', stamps.length === ROWS.length,
        stamps.length + ' cells for ' + ROWS.length + ' rows');

  check("today's row keeps the plain clock, no date in front of it",
        stamps[0] === '01:46:17', stamps[0]);
  check("today's stamp has no date separator",
        stamps[0] && !stamps[0].includes('-'), stamps[0]);

  check("yesterday's row carries its month and day",
        stamps[1] === dayStamp(1).slice(5) + ' 22:11', stamps[1]);
  check("a row from nine days ago carries its month and day too",
        stamps[2] === dayStamp(9).slice(5) + ' 20:33', stamps[2]);

  check('an old row and a current one never print the same stamp',
        new Set([stamps[0], stamps[1], stamps[2]]).size === 3,
        stamps.join(' | '));

  check('the failed row is still flagged as failed',
        rowOf(dayStamp(9).slice(5) + ' 20:33')
        && /<span class="err">\[failed\]<\/span>/.test(rendered), rendered);

  check('a row without a timestamp shows a dash instead of nothing',
        stamps[3] === '—', JSON.stringify(stamps[3]));

  // The helper is the contract too: suites that reuse it get the same rule.
  check('recentStamp stays time-only for today',
        api.recentStamp(dayStamp(0) + 'T12:34:56') === '12:34:56',
        api.recentStamp(dayStamp(0) + 'T12:34:56'));
  check('recentStamp stays time-only when given seconds past midnight',
        api.recentStamp(dayStamp(0) + 'T00:00:00') === '00:00:00',
        api.recentStamp(dayStamp(0) + 'T00:00:00'));
  check('recentStamp refuses to invent a date for a stamp it cannot read',
        api.recentStamp('') === '—' && api.recentStamp(undefined) === '—',
        api.recentStamp('') + ' / ' + api.recentStamp(undefined));
  recentPayload = {unchanged: true, revision: 'r1'};
  await api.loadRecent();
  check('an unchanged response keeps the original rows',
        recentUrl.includes('watch=1&rev=r1')
        && list.children.length === originalRows.length
        && originalRows.every((node, i) => node === list.children[i]));

  const newest = {...ROWS[0], iso: dayStamp(0) + 'T23:51:00'};
  recentPayload = {rows: [newest, ...ROWS.slice(0, -1)], total: ROWS.length + 1, revision: 'r2'};
  await api.loadRecent();
  check('a new request prepends one row and retains the previous visible rows',
        list.children[0].innerHTML.includes('23:51:00')
        && list.children.length === originalRows.length
        && originalRows.slice(0, -1).every((node, i) => node === list.children[i + 1]));

  // ---- 渠道类型列（#recentList）：五类 realm + 缺失/未知，逐行核对新格 ----
  const CHANNEL_ROWS = [
    {iso: dayStamp(0) + 'T09:00:01', model: 'm-intl', outcome: 'completed',
     total_tokens: 11, elapsed_ms: 1000, account: 'uid-1', realm: 'intl'},
    {iso: dayStamp(0) + 'T09:00:02', model: 'm-cn', outcome: 'completed',
     total_tokens: 12, elapsed_ms: 1000, account: 'uid-1', realm: 'cn'},
    {iso: dayStamp(0) + 'T09:00:03', model: 'm-codearts', outcome: 'completed',
     total_tokens: 13, elapsed_ms: 1000, account: 'uid-1', realm: 'codearts'},
    {iso: dayStamp(0) + 'T09:00:04', model: 'm-raccoon', outcome: 'completed',
     total_tokens: 14, elapsed_ms: 1000, account: 'uid-1', realm: 'raccoon'},
    {iso: dayStamp(0) + 'T09:00:05', model: 'm-quwork', outcome: 'completed',
     total_tokens: 15, elapsed_ms: 1000, account: 'uid-1', realm: 'quwork'},
    {iso: dayStamp(0) + 'T09:00:06', model: 'm-missing', outcome: 'completed',
     total_tokens: 16, elapsed_ms: 1000, account: 'uid-1'},
    {iso: dayStamp(0) + 'T09:00:07', model: 'm-unknown', outcome: 'completed',
     total_tokens: 17, elapsed_ms: 1000, account: 'uid-1', realm: 'other-realm'},
  ];
  const channelTexts = () => list.children.map(node => {
    const m = node.innerHTML.match(/<span class="ch"[^>]*>([^<]*)<\/span>/);
    return m ? m[1].trim() : null;
  });
  const wantChannels = ['国际版', '国内版', 'CodeArts', '小浣熊', 'QuWork', '—', '—'];
  recentPayload = {rows: CHANNEL_ROWS, total: CHANNEL_ROWS.length, page: 1,
                   total_pages: 1, revision: 'r3'};
  await api.loadRecent();
  check('every row gets a channel-type cell keyed by its own realm',
        JSON.stringify(channelTexts()) === JSON.stringify(wantChannels),
        JSON.stringify(channelTexts()));
  check('channel cells use the shared data-label for the column name',
        list.children.every(node => node.innerHTML.includes('data-label="渠道类型"')));
  const channelNodes = list.children.slice();

  recentPayload = {unchanged: true, revision: 'r3'};
  await api.loadRecent();
  check('unchanged refresh keeps every row and its channel cell',
        list.children.length === channelNodes.length &&
        list.children.every((node, i) => node === channelNodes[i]) &&
        JSON.stringify(channelTexts()) === JSON.stringify(wantChannels),
        JSON.stringify(channelTexts()));

  // 增量刷新：新请求插到最前面，旧行的渠道类型跟着原节点一起后移，不能串格。
  const fresh = {...CHANNEL_ROWS[0], iso: dayStamp(0) + 'T09:30:00', model: 'm-fresh'};
  const shifted = [fresh, ...CHANNEL_ROWS.slice(0, -1)];
  recentPayload = {rows: shifted, total: shifted.length, page: 1,
                   total_pages: 1, revision: 'r4'};
  await api.loadRecent();
  check('incremental refresh prepends the new row with its own channel without mixing old cells',
        JSON.stringify(channelTexts()) ===
          JSON.stringify(['国际版', ...wantChannels.slice(0, -1)]) &&
        list.children.slice(1).every((node, i) => node === channelNodes[i]),
        JSON.stringify(channelTexts()));

  // 同一行其它字段完全一样、只改 realm：节点必须重画，渠道不能沿用旧文字。
  const relabeled = CHANNEL_ROWS.map((row, i) => i === 0 ? {...row, realm: 'raccoon'} : row);
  recentPayload = {rows: relabeled, total: relabeled.length, page: 1,
                   total_pages: 1, revision: 'r5'};
  await api.loadRecent();
  check('a changed realm replaces the channel cell even when every other field is unchanged',
        channelTexts()[0] === '小浣熊' &&
        JSON.stringify(channelTexts()) ===
          JSON.stringify(['小浣熊', '国内版', 'CodeArts', '小浣熊', 'QuWork', '—', '—']),
        JSON.stringify(channelTexts()));

  // CSS/静态列名：表头与行是同一套 4 列网格，新列有样式，窄屏另有 4 列规则。
  const html = dashboardHtml();
  const colsOf = expr => {
    let depth = 0, cols = 0, token = false;
    for (const ch of expr) {
      if (ch === '(') { depth += 1; token = true; }
      else if (ch === ')') depth -= 1;
      else if (/\s/.test(ch) && depth === 0) {
        if (token) { cols += 1; token = false; }
      }
      else token = true;
    }
    return cols + (token ? 1 : 0);
  };
  const gridRule = html.match(/#pageAnalytics \.recent-head,\s*#pageAnalytics \.recent-item\{[^}]*grid-template-columns:([^;}]+)/);
  check('recent header and rows share a four-column grid with a dedicated channel column',
        Boolean(gridRule) && colsOf(gridRule[1]) === 4 &&
        gridRule[1].includes('minmax(48px,max-content)') &&
        gridRule[1].includes('minmax(0,1fr)'),
        gridRule && gridRule[1]);
  check('channel column has its own style and the static header names the four columns',
        /#pageAnalytics \.recent-item \.ch\{/.test(html) &&
        html.includes('class="recent-head" id="recentListHead"') &&
        html.includes('<span>时间</span><span>渠道类型</span><span>模型 → 账号</span>'));
  const mobileRule = html.match(/@media \(max-width:640px\)\{\s*#pageAnalytics \.recent-head,\s*#pageAnalytics \.recent-item\{grid-template-columns:([^;}]+)/);
  check('phone-width media query keeps four shrinkable columns without fixed overflow',
        Boolean(mobileRule) && colsOf(mobileRule[1]) === 4 &&
        mobileRule[1].includes('minmax(0,1fr)') && mobileRule[1].includes('auto'),
        mobileRule && mobileRule[1]);

  console.log('recent-requests timestamp assertions passed (' + checks + ' checks)');
})();
