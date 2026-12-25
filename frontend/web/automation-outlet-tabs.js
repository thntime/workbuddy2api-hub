/* 任务与福利：六出口页签、三出口签到页与按出口分开的签到记录。
 *
 * 六个页签：全部 / 国际版 / 国内版 / CodeArts / 小浣熊 / QuWork。
 * 「全部」按出口逐块展示（不把不同渠道的记录混成一张表）；单选出口只显示该出口
 * 的整页。三个新出口页复用原自动化面板的控件 ID，保持账号页上的测试入口不受影响。
 */
(function(){
  "use strict";

  var OUTLETS = ["all", "intl", "cn", "codearts", "raccoon", "quwork"];
  var LABELS = {all: "全部", intl: "国际版", cn: "国内版", codearts: "CodeArts", raccoon: "小浣熊", quwork: "QuWork"};
  var RECORD_TITLES = {intl: "国际版签到记录", cn: "国内版签到记录", codearts: "CodeArts 签到记录", raccoon: "小浣熊签到记录", quwork: "QuWork 签到记录"};
  var ACTIVE_KEY = "wb-task-outlet";
  var RANGE_KEY = "wb-task-record-range";
  var activeOutlet = "all";
  var settingsCache = null;
  var selected = {codearts: {}, raccoon: {}, quwork: {}};
  var selectedInit = {codearts: false, raccoon: false, quwork: false};
  var outletPagesBuilt = false;
  var recordBuilt = {};
  var recordState = {};
  var settingsLoading = false;

  function byId(id){ return document.getElementById(id); }
  function qsa(root, sel){ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(v){
    if(typeof window.esc === "function") return window.esc(v);
    return String(v == null ? "" : v).replace(/[&<>"']/g, function(c){
      return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c];
    });
  }
  function fmt(v){
    if(typeof window.fmt === "function") return window.fmt(v);
    var n = Number(v);
    return isFinite(n) ? String(n) : "—";
  }
  function toastMsg(text, tone){
    if(typeof window.toast === "function") { try{ window.toast(text, tone); return; }catch(e){} }
  }
  function readJson(url, options){
    if(typeof window.getJSON === "function") return window.getJSON(url, options);
    return fetch(url, Object.assign({credentials: "same-origin"}, options || {})).then(function(res){
      return res.json().then(function(body){
        if(!res.ok) throw new Error((body && (body.error || body.message)) || ("HTTP " + res.status));
        return body;
      });
    });
  }
  function postJson(url, body){
    if(typeof window.postJSON === "function") return window.postJSON(url, body);
    return readJson(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})});
  }
  function keyPart(k){ return k.charAt(0).toUpperCase() + k.slice(1); }
  function storeGet(storage, key){
    try{ return storage.getItem(key); }catch(e){ return ""; }
  }
  function storeSet(storage, key, value){
    try{ storage.setItem(key, value); }catch(e){}
  }
  function isVisible(el){
    var node = el;
    while(node && node.nodeType === 1){
      if(node.hidden) return false;
      if(node.style && String(node.style.display || "").toLowerCase() === "none") return false;
      if(node.classList && node.classList.contains("tw-hidden")) return false;
      node = node.parentNode;
    }
    return true;
  }
  function timeText(value){
    if(!value) return "—";
    var text = String(value);
    if(/^\d+(\.\d+)?$/.test(text)){
      var n = Number(text);
      if(n > 1e12) n = n / 1000;
      try{ return new Date(n * 1000).toLocaleString("zh-CN", {hour12: false}); }catch(e){ return text; }
    }
    return text.replace("T", " ").slice(0, 16);
  }
  function accountName(a){
    return (a && (a.nickname || a.name || a.user_name || a.uid)) || "—";
  }
  function accountCredit(a){
    if(!a) return null;
    var c = a.credits;
    if(c && typeof c === "object" && c.remain != null) return Number(c.remain);
    if(typeof c === "number") return c;
    if(a.credit != null) return Number(a.credit);
    if(a.credit_remain != null) return Number(a.credit_remain);
    return null;
  }
  function accountCheckedToday(a){
    var c = a && a.checkin;
    if(!c || typeof c !== "object") return "—";
    if(c.ok) return "已签到";
    if(c.message) return String(c.message).slice(0, 24);
    return "—";
  }
  function accountEnabled(a){
    return !(a && (a.disabled || a.manual_disabled || a.needs_relogin));
  }
  function overviewOf(key){
    if(key === "codearts") return window.CODEARTS_OVERVIEW || null;
    if(key === "raccoon") return window.RACCOON_OVERVIEW || null;
    if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.overview) return window.QuWorkAccounts.overview() || null;
    return null;
  }
  function accountsOf(key){
    if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.accounts) return window.QuWorkAccounts.accounts() || [];
    var ov = overviewOf(key);
    return (ov && ov.accounts) || [];
  }
  function latestCheckin(accounts){
    var best = null;
    (accounts || []).forEach(function(a){
      var c = a && a.checkin;
      if(!c) return;
      if(!best || String(c.checked_at || "") > String(best.checked_at || "")) best = c;
    });
    return best;
  }
  function nextRun(accounts){
    var vals = (accounts || []).map(function(a){ return Number(a && a.next_checkin_at || 0); })
      .filter(function(v){ return v > Date.now() / 1000; });
    return vals.length ? Math.min.apply(null, vals) : 0;
  }

  /* ---- 六页签 ---- */
  function updateTabButtons(){
    qsa(document, "#taskOutletTabs [data-task-outlet]").forEach(function(btn){
      var on = btn.getAttribute("data-task-outlet") === activeOutlet;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
  }
  function applyVisibility(){
    qsa(document, "#pageTasks [data-task-outlet-block]").forEach(function(el){
      var realms = String(el.getAttribute("data-task-outlet-block") || "").split(/\s+/);
      var show = activeOutlet === "all" || realms.indexOf(activeOutlet) >= 0;
      el.hidden = !show;
    });
  }
  function loadVisibleRecords(){
    Object.keys(RECORD_TITLES).forEach(function(realm){
      if(!isVisible(document.querySelector('[data-record-realm="' + realm + '"]'))) return;
      var st = recordState[realm];
      if(!st || st.loading) return;
      if(!st.loaded) taskRecordLoad(realm, false);
    });
  }
  function taskOutletSwitch(key, silent){
    if(OUTLETS.indexOf(key) < 0) key = "all";
    activeOutlet = key;
    updateTabButtons();
    applyVisibility();
    storeSet(window.sessionStorage, ACTIVE_KEY, key);
    if(!silent) loadVisibleRecords();
  }

  /* ---- 三个新出口页 ---- */
  function pageHtml(key){
    var label = LABELS[key];
    var cap = "auto" + keyPart(key);
    var withLow = key !== "codearts";
    var lowHtml = withLow
      ? '<label>低积分阈值 <input id="' + cap + 'LowThreshold" type="number" min="0" step="1" value="0" class="tw-control tw-control-compact" style="width:80px"></label>'
      : "";
    return '<section class="task-outlet-page" data-task-outlet-block="' + key + '" hidden>'
      + '<div class="tw-section-head"><div class="tw-section-lead">'
      + '<h2 class="tw-section-title">' + label + ' 每日签到</h2>'
      + '<div class="tw-help-tight">' + label + ' 账号签到、随机窗口与签到记录；账号选择为空时按全部启用账号执行。</div>'
      + '</div><div class="tw-inline-actions">'
      + '<button type="button" class="primary" onclick="taskOutletCheckin(\'' + key + '\',this)">一键签到</button>'
      + '<button type="button" class="sec" onclick="taskOutletSelectAll(\'' + key + '\')">全选</button>'
      + '<button type="button" class="sec" onclick="taskOutletSelectNone(\'' + key + '\')">清空选择</button>'
      + '</div></div>'
      + '<div class="task-outlet-stats">'
      + '<div class="task-outlet-stat"><div class="k">账号</div><div class="v" id="outlet' + keyPart(key) + 'StatTotal">-</div></div>'
      + '<div class="task-outlet-stat"><div class="k">今日已签</div><div class="v" id="outlet' + keyPart(key) + 'StatChecked">-</div></div>'
      + '<div class="task-outlet-stat"><div class="k">剩余积分合计</div><div class="v" id="outlet' + keyPart(key) + 'StatCredits">-</div></div>'
      + '<div class="task-outlet-stat"><div class="k">下次自动签到</div><div class="v" id="outlet' + keyPart(key) + 'StatNext">-</div></div>'
      + '</div>'
      + '<div class="tw-help-tight" id="' + cap + 'Summary">状态加载中…</div>'
      + '<div class="task-outlet-accounts table-wrap" style="margin-top:10px">'
      + '<table class="data-cards"><thead><tr><th style="width:32px"><input type="checkbox" aria-label="全选账号" onchange="taskOutletSelectAll(\'' + key + '\',this.checked)"></th><th>账号</th><th>剩余积分</th><th>任务</th><th>今日签到</th><th style="width:88px">操作</th></tr></thead>'
      + '<tbody id="outlet' + keyPart(key) + 'Accounts"></tbody></table></div>'
      + '<div class="task-outlet-settings">'
      + '<label><input id="' + cap + 'AutoCheckin" type="checkbox"> 定时自动签到</label>'
      + '<label>随机签到窗口 <input id="' + cap + 'WindowStart" type="time" value="08:00" class="tw-control tw-control-compact"> ~ <input id="' + cap + 'WindowEnd" type="time" value="22:00" class="tw-control tw-control-compact"></label>'
      + '<label>账号间随机延时 <input id="' + cap + 'DelayMin" type="number" min="0" max="300" step="1" value="3" class="tw-control tw-control-compact" style="width:68px"> ~ <input id="' + cap + 'DelayMax" type="number" min="0" max="600" step="1" value="8" class="tw-control tw-control-compact" style="width:68px"> 秒</label>'
      + '<label>整点错峰 <input id="' + cap + 'Jitter" type="number" min="0" max="59" step="1" value="0" class="tw-control tw-control-compact" style="width:68px"> 分钟</label>'
      + lowHtml
      + '<label>测试模型 <input id="' + cap + 'TestModel" type="text" placeholder="留空自动" class="tw-control tw-control-compact" style="width:150px"></label>'
      + '<button type="button" class="sec" onclick="automationSaveOutlet(\'' + key + '\',this)">保存</button>'
      + '<button type="button" class="primary" onclick="automationRunOutlet(\'' + key + '\',this)">立即执行</button>'
      + '<button type="button" class="sec" onclick="automationRefreshOutlet(\'' + key + '\')">刷新</button>'
      + '<span id="' + cap + 'Hint" class="tw-inline-note"></span>'
      + '</div>'
      + '<div class="task-record-mount" data-record-realm="' + key + '"></div>'
      + '</section>';
  }
  function buildOutletPages(){
    if(outletPagesBuilt) return;
    var host = byId("taskOutletPages");
    if(!host) return;
    host.innerHTML = ["codearts", "raccoon", "quwork"].map(pageHtml).join("");
    outletPagesBuilt = true;
  }
  function setHint(key, text, ok){
    var el = byId("auto" + keyPart(key) + "Hint");
    if(!el) return;
    el.textContent = text || "";
    el.style.color = ok ? "var(--good)" : "var(--bad)";
  }
  function renderSummary(key){
    var accounts = accountsOf(key);
    var total = accounts.length;
    var enabled = accounts.filter(accountEnabled).length;
    var checked = accounts.filter(function(a){ return a && a.checkin && a.checkin.ok; }).length;
    var credit = 0, known = false;
    accounts.forEach(function(a){ var c = accountCredit(a); if(c != null && isFinite(c)){ credit += c; known = true; } });
    var totalEl = byId("outlet" + keyPart(key) + "StatTotal");
    var checkedEl = byId("outlet" + keyPart(key) + "StatChecked");
    var creditEl = byId("outlet" + keyPart(key) + "StatCredits");
    var nextEl = byId("outlet" + keyPart(key) + "StatNext");
    if(totalEl) totalEl.textContent = String(enabled) + "/" + String(total);
    if(checkedEl) checkedEl.textContent = String(checked);
    if(creditEl) creditEl.textContent = known ? fmt(Math.round(credit * 100) / 100) : "—";
    if(nextEl) nextEl.textContent = nextRun(accounts) ? timeText(nextRun(accounts)) : "—";
    var summary = byId("auto" + keyPart(key) + "Summary");
    if(summary){
      var last = latestCheckin(accounts);
      summary.textContent = "可用 " + enabled + "/" + total
        + " · 下次执行 " + (nextRun(accounts) ? timeText(nextRun(accounts)) : "—")
        + " · 上次结果 " + (last ? ((last.ok ? "成功" : "未完成") + " " + timeText(last.checked_at) + (last.message ? " · " + last.message : "")) : "—");
    }
  }
  function renderOutletAccounts(key){
    var tbody = byId("outlet" + keyPart(key) + "Accounts");
    if(!tbody) return;
    var accounts = accountsOf(key);
    if(!accounts.length){
      tbody.innerHTML = '<tr><td colspan="6" class="empty">暂无账号</td></tr>';
      return;
    }
    if(!selectedInit[key]){
      accounts.forEach(function(a){ if(accountEnabled(a) && a.uid) selected[key][a.uid] = true; });
      selectedInit[key] = true;
    }
    var rows = accounts.map(function(a){
      var uid = String(a.uid || "");
      var check = selected[key][uid] ? " checked" : "";
      var disabled = accountEnabled(a) ? "" : ' style="opacity:.55"';
      var credit = accountCredit(a);
      var detail = key === "codearts" ? 'codeartsCreditsDetail' : (key === "raccoon" ? 'raccoonCreditsDetail' : 'QuWorkAccounts.creditsDetail');
      return '<tr' + disabled + '>'
        + '<td><input type="checkbox" data-outlet="' + key + '" data-uid="' + esc(uid) + '"' + check + ' onchange="taskOutletToggleUid(\'' + key + '\',this)"></td>'
        + '<td title="' + esc(uid) + '">' + esc(accountName(a)) + '</td>'
        + '<td>' + (credit == null ? "—" : fmt(credit)) + '</td>'
        + '<td>' + (a && a.tasks_enabled === false ? "任务关闭" : (a && a.disabled ? "已停用" : "启用")) + '</td>'
        + '<td>' + esc(accountCheckedToday(a)) + '</td>'
        + '<td><button type="button" class="sec mini" onclick="' + detail + '(\'' + esc(uid) + '\')">积分明细</button></td>'
        + '</tr>';
    });
    tbody.innerHTML = rows.join("");
  }
  function renderOutlet(key){
    renderSummary(key);
    renderOutletAccounts(key);
  }
  function renderAllOutlets(){
    ["codearts", "raccoon", "quwork"].forEach(renderOutlet);
  }
  function taskOutletToggleUid(key, checkbox){
    var uid = checkbox && checkbox.getAttribute ? checkbox.getAttribute("data-uid") : "";
    if(!uid) return;
    if(checkbox.checked) selected[key][uid] = true; else delete selected[key][uid];
  }
  function taskOutletSelectAll(key, checked){
    var on = checked !== false;
    selectedInit[key] = true;
    accountsOf(key).forEach(function(a){
      if(!a.uid) return;
      if(on) selected[key][a.uid] = true; else delete selected[key][a.uid];
    });
    renderOutletAccounts(key);
    var header = document.querySelector('[data-task-outlet-block="' + key + '"] thead input[type="checkbox"]');
    if(header) header.checked = on;
  }
  function taskOutletSelectNone(key){ taskOutletSelectAll(key, false); }
  function selectedUids(key){
    return Object.keys(selected[key]).filter(function(uid){ return selected[key][uid]; });
  }

  /* ---- 设置 ---- */
  function hm(part, fallback){
    var p = part || fallback;
    if(!p || p.length < 2) p = fallback;
    return String(p[0]).padStart(2, "0") + ":" + String(p[1]).padStart(2, "0");
  }
  function parseTime(text, fallback){
    var m = /^(\d{1,2}):(\d{2})$/.exec(String(text || ""));
    if(!m) return fallback;
    return [Math.max(0, Math.min(23, Number(m[1]))), Math.max(0, Math.min(59, Number(m[2])))];
  }
  function applySettings(){
    if(!settingsCache) return;
    ["codearts", "raccoon", "quwork"].forEach(function(key){
      var cap = "auto" + keyPart(key);
      var sec = settingsCache[key] || {};
      var cb = byId(cap + "AutoCheckin");
      if(cb) cb.checked = sec.credits_auto_claim !== undefined ? !!sec.credits_auto_claim : key !== "codearts";
      var win = ((settingsCache.checkin_windows || {})[key]) || [[8,0],[22,0]];
      var a = byId(cap + "WindowStart"), b = byId(cap + "WindowEnd");
      if(a) a.value = hm(win[0], [8,0]);
      if(b) b.value = hm(win[1], [22,0]);
      var stag = ((settingsCache.checkin_stagger || {})[key]) || {};
      var dmin = byId(cap + "DelayMin"), dmax = byId(cap + "DelayMax"), jit = byId(cap + "Jitter");
      if(dmin) dmin.value = stag.delay_min != null ? stag.delay_min : 3;
      if(dmax) dmax.value = stag.delay_max != null ? stag.delay_max : 8;
      if(jit) jit.value = stag.jitter_minutes != null ? stag.jitter_minutes : 0;
      var th = byId(cap + "LowThreshold");
      if(th) th.value = (settingsCache.low_credit_threshold || {})[key] != null ? settingsCache.low_credit_threshold[key] : 0;
    });
  }
  function loadSettings(){
    if(settingsLoading) return Promise.resolve(settingsCache);
    settingsLoading = true;
    return readJson("/settings").then(function(data){
      settingsCache = data || {};
      applySettings();
      return settingsCache;
    }).catch(function(e){
      ["codearts", "raccoon", "quwork"].forEach(function(k){
        setHint(k, "读取设置失败：" + (e.message || e), false);
      });
      return null;
    }).finally(function(){ settingsLoading = false; });
  }
  function settingsPayload(key){
    var cap = "auto" + keyPart(key);
    var payload = {};
    payload[key] = {credits_auto_claim: !!(byId(cap + "AutoCheckin") || {}).checked};
    payload.checkin_windows = {};
    payload.checkin_windows[key] = {
      start: (byId(cap + "WindowStart") || {}).value || "08:00",
      end: (byId(cap + "WindowEnd") || {}).value || "22:00"
    };
    payload.checkin_stagger = {};
    payload.checkin_stagger[key] = {
      delay_min: Number((byId(cap + "DelayMin") || {}).value || 0),
      delay_max: Number((byId(cap + "DelayMax") || {}).value || 0),
      jitter_minutes: Number((byId(cap + "Jitter") || {}).value || 0)
    };
    if(key !== "codearts"){
      payload.low_credit_threshold = {};
      payload.low_credit_threshold[key] = Number((byId(cap + "LowThreshold") || {}).value || 0);
    }
    return payload;
  }
  function saveOutlet(key, btn){
    if(btn) btn.disabled = true;
    return postJson("/settings/save", settingsPayload(key)).then(function(){
      return loadSettings();
    }).then(function(){
      setHint(key, "已保存", true);
      return loadOverview(key);
    }).catch(function(e){
      setHint(key, "保存失败：" + (e.message || e), false);
    }).finally(function(){ if(btn) btn.disabled = false; });
  }

  /* ---- 概览刷新 ---- */
  function loadOverview(key){
    var p = Promise.resolve(null);
    try{
      if(key === "codearts" && typeof window.loadCodeartsOverview === "function") p = window.loadCodeartsOverview(true);
      else if(key === "raccoon" && typeof window.loadRaccoonOverview === "function") p = window.loadRaccoonOverview(true);
      else if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.ensureLoaded) p = window.QuWorkAccounts.ensureLoaded(true);
    }catch(e){ p = Promise.resolve(null); }
    return Promise.resolve(p).then(function(){
      renderOutlet(key);
    }).catch(function(e){
      setHint(key, "刷新状态失败：" + (e.message || e), false);
      renderOutlet(key);
    });
  }

  /* ---- 立即执行 ---- */
  function taskOutletCheckin(key, btn){
    if(btn) btn.disabled = true;
    var uids = selectedUids(key);
    var path = key === "codearts" ? "/codearts/accounts/checkin"
      : key === "raccoon" ? "/raccoon/accounts/checkin" : "/quwork/accounts/checkin";
    var body = uids.length ? {uids: uids} : {};
    setHint(key, "签到中…", true);
    return postJson(path, body).then(function(res){
      var results = (res && res.results) || [];
      var ok = results.length ? results.filter(function(x){ return x.ok; }).length : (res && res.ok ? 1 : 0);
      setHint(key, "已处理 " + (results.length || ok) + " 个账号，成功 " + ok + " 个", ok > 0);
      if(res && res.message) setHint(key, res.message, !!res.ok);
      return loadOverview(key);
    }).catch(function(e){
      setHint(key, "执行失败：" + (e.message || e), false);
    }).finally(function(){
      if(btn) btn.disabled = false;
      taskRecordRefreshVisible();
    });
  }
  function pauseOutlet(key){
    var cb = byId("auto" + keyPart(key) + "AutoCheckin");
    if(cb) cb.checked = false;
    return saveOutlet(key, null);
  }

  /* ---- 分出口签到记录 ---- */
  function recordTaskLabel(realm, task){
    if(task === "checkin") return realm === "intl" ? "国际版签到" : "每日签到";
    if(task === "daily_chat") return "每日活跃";
    return task || "—";
  }
  function recordTriggerLabel(trigger){
    return {scheduler: "定时", manual: "手动", account_add: "添加账号", account_import: "导入", unknown: "未知"}[trigger] || trigger || "—";
  }
  function recordAccountOptions(realm, current){
    var list = realm === "intl" || realm === "cn" ? (window.ACCOUNTS || []).filter(function(a){ return (a.realm || "cn") === realm; }) : accountsOf(realm);
    var html = '<option value="">全部账号</option>';
    (list || []).forEach(function(a){
      var uid = String(a.uid || "");
      if(!uid) return;
      html += '<option value="' + esc(uid) + '"' + (uid === current ? " selected" : "") + '>' + esc(accountName(a)) + '</option>';
    });
    return html;
  }
  function recordTemplate(realm){
    var taskOptions = realm === "intl" ? '<option value="daily_chat">历史国际版活跃（已下线）</option>' : "";
    return '<div class="tw-section-head"><h2 class="tw-section-title">' + RECORD_TITLES[realm]
      + ' <em id="rec-' + realm + '-count"></em></h2><div class="tw-inline-actions">'
      + '<select id="rec-' + realm + '-range" class="slot-select" aria-label="时间区间">'
      + '<option value="today">今日</option><option value="1d">近 1 天</option><option value="7d">近 7 天</option><option value="30d">近 30 天</option><option value="90d">近 90 天</option><option value="all">全部</option></select>'
      + '<select id="rec-' + realm + '-task" class="slot-select" aria-label="任务"><option value="">全部任务</option><option value="checkin">签到</option>' + taskOptions + '</select>'
      + '<select id="rec-' + realm + '-result" class="slot-select" aria-label="结果"><option value="">全部结果</option><option value="ok">成功</option><option value="failed">失败</option></select>'
      + '<select id="rec-' + realm + '-account" class="slot-select" aria-label="账号">' + recordAccountOptions(realm, "") + '</select>'
      + '<button type="button" class="sec mini" onclick="taskRecordReload(\'' + realm + '\')">刷新</button>'
      + '</div></div><div class="table-wrap task-record-list" id="rec-' + realm + '-list"><div class="empty">正在读取…</div></div>'
      + '<div class="tw-pagination tw-hidden" id="rec-' + realm + '-more"><span id="rec-' + realm + '-more-info"></span><button type="button" class="sec mini" onclick="taskRecordLoad(\'' + realm + '\',true)">加载更多</button></div>';
  }
  function initRecordMounts(){
    qsa(document, ".task-record-mount[data-record-realm]").forEach(function(mount){
      var realm = mount.getAttribute("data-record-realm");
      if(!realm || recordBuilt[realm]) return;
      mount.innerHTML = recordTemplate(realm);
      recordBuilt[realm] = true;
      recordState[realm] = {
        range: storeGet(window.localStorage, RANGE_KEY) || "7d",
        task: "", result: "", uid: "", limit: 100, loading: false, loaded: false
      };
      var rangeEl = byId("rec-" + realm + "-range");
      if(rangeEl) rangeEl.value = recordState[realm].range;
      ["range", "task", "result", "account"].forEach(function(kind){
        var el = byId("rec-" + realm + "-" + kind);
            if(el) el.addEventListener("change", function(){
          if(kind === "range") taskRecordReload(realm); else taskRecordReload(realm);
        });
      });
    });
  }
  function recordQuery(realm, limit){
    var st = recordState[realm] || {};
    var params = ["realm=" + encodeURIComponent(realm), "range=" + encodeURIComponent(st.range || "7d"),
      "limit=" + encodeURIComponent(String(limit || 100))];
    if(st.task) params.push("task=" + encodeURIComponent(st.task));
    if(st.result) params.push("result=" + encodeURIComponent(st.result));
    if(st.uid) params.push("uid=" + encodeURIComponent(st.uid));
    params.push("_=" + String(Date.now()));
    return "/activity/history?" + params.join("&");
  }
  function renderRecords(realm, data){
    var list = byId("rec-" + realm + "-list");
    if(!list) return;
    var rows = (data && data.rows) || [];
    var count = byId("rec-" + realm + "-count");
    if(count) count.textContent = data && data.total != null ? "共 " + data.total + " 条" : "";
    if(!rows.length){
      list.innerHTML = '<div class="empty">暂无记录</div>';
    }else{
      list.innerHTML = '<table class="data-cards"><thead><tr><th>时间</th><th>账号</th><th>任务</th><th>来源</th><th>结果</th><th>说明</th></tr></thead><tbody>'
        + rows.map(function(r){
          return '<tr><td style="white-space:nowrap" data-sort="' + esc(r.ts || "") + '">' + esc(timeText(r.ts)) + '</td>'
            + '<td title="' + esc(r.uid || "") + '">' + esc(r.nickname || (r.uid || "").slice(0, 8) || "—") + '</td>'
            + '<td>' + esc(recordTaskLabel(realm, r.task)) + '</td>'
            + '<td>' + esc(recordTriggerLabel(r.trigger)) + '</td>'
            + '<td><span class="badge ' + (r.ok ? "ok" : "bad") + '">' + (r.ok ? "成功" : "失败") + '</span></td>'
            + '<td' + (r.message ? ' title="' + esc(r.message) + '"' : '') + '>' + esc(r.message || "") + '</td></tr>';
        }).join("") + '</tbody></table>';
    }
    var more = byId("rec-" + realm + "-more");
    var info = byId("rec-" + realm + "-more-info");
    var st = recordState[realm] || {};
    var total = data && data.total != null ? Number(data.total) : rows.length;
    if(more) more.classList.toggle("tw-hidden", rows.length >= total);
    if(info) info.textContent = "已显示 " + rows.length + " / " + total + " 条";
  }
  function taskRecordLoad(realm, more, force){
    var st = recordState[realm];
    if(!st || st.loading) return Promise.resolve(null);
    if(!more) st.limit = 100;
    if(more) st.limit = Math.min(1000, st.limit + 100);
    st.loading = true;
    var list = byId("rec-" + realm + "-list");
    if(list && !st.loaded) list.innerHTML = '<div class="empty">正在读取…</div>';
    return Promise.resolve(readJson(recordQuery(realm, st.limit))).then(function(data){
      st.loaded = true;
      renderRecords(realm, data || {});
      return data;
    }).catch(function(e){
      if(list) list.innerHTML = '<div class="empty">加载失败：' + esc(e.message || e) + '</div>';
    }).finally(function(){ st.loading = false; });
  }
  function taskRecordReload(realm){
    var st = recordState[realm];
    if(st){
      st.range = (byId("rec-" + realm + "-range") || {}).value || "7d";
      st.task = (byId("rec-" + realm + "-task") || {}).value || "";
      st.result = (byId("rec-" + realm + "-result") || {}).value || "";
      st.uid = (byId("rec-" + realm + "-account") || {}).value || "";
      storeSet(window.localStorage, RANGE_KEY, st.range);
    }
    return taskRecordLoad(realm, false, true);
  }
  function taskRecordRefreshVisible(){
    Object.keys(RECORD_TITLES).forEach(function(realm){
      if(!isVisible(document.querySelector('[data-record-realm="' + realm + '"]'))) return;
      taskRecordLoad(realm, false, true);
    });
  }

  /* ---- 旧接口适配 ---- */
  window.taskOutletSwitch = taskOutletSwitch;
  window.__taskOutletSwitchImpl = taskOutletSwitch;
  window.taskOutletToggleUid = taskOutletToggleUid;
  window.taskOutletSelectAll = taskOutletSelectAll;
  window.taskOutletSelectNone = taskOutletSelectNone;
  window.taskOutletCheckin = taskOutletCheckin;
  window.taskRecordLoad = taskRecordLoad;
  window.taskRecordReload = taskRecordReload;
  window.taskRecordRefreshVisible = taskRecordRefreshVisible;
  window.__automationSwitchOutletImpl = taskOutletSwitch;
  window.__automationSaveOutletImpl = saveOutlet;
  window.__automationRunOutletImpl = taskOutletCheckin;
  window.__automationRefreshOutletImpl = function(key){ return loadOverview(key); };
  window.__automationSelectAllOutletImpl = function(key){ taskOutletSelectAll(key, true); };
  window.__automationPauseOutletImpl = pauseOutlet;
  window.__automationShowRecordsImpl = function(key){
    taskOutletSwitch(key);
    var mount = document.querySelector('[data-record-realm="' + key + '"]');
    if(mount && mount.scrollIntoView) mount.scrollIntoView({behavior: "smooth", block: "start"});
    taskRecordReload(key);
  };
  window.__automationCloseRecordsImpl = function(){};

  function boot(){
    buildOutletPages();
    initRecordMounts();
    var saved = storeGet(window.sessionStorage, ACTIVE_KEY) || "all";
    activeOutlet = OUTLETS.indexOf(saved) >= 0 ? saved : "all";
    taskOutletSwitch(activeOutlet, true);
    loadSettings();
    ["codearts", "raccoon", "quwork"].forEach(function(key){
      renderOutlet(key);
      loadOverview(key);
    });
    // 账号页或概览刷新后同步这里的状态。
    var timer = setInterval(function(){
      if(document.hidden) return;
      ["codearts", "raccoon", "quwork"].forEach(function(key){
        if(isVisible(document.querySelector('[data-task-outlet-block="' + key + '"]'))) renderOutlet(key);
      });
    }, 15000);
    try{ window.addEventListener("beforeunload", function(){ clearInterval(timer); }); }catch(e){}
  }
  if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
