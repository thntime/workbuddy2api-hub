/* QuWork 第五出口账号区：从 dashboard.html 搬出的前端切片（样式见 quwork-accounts.css），
   由 wb_panel_assets 在渲染 dashboard 时内联。
   对外只暴露 window.QuWorkAccounts：状态用 overview()/accounts()/usageByAccount()/ensureLoaded()
   等窄方法读取，本区动作也挂在这个对象上；其它区域不再直接读 QUWORK_* 状态或调用 quworkXxx 全局。 */
(function(){
  "use strict";
  var QW_OVERVIEW = null;
  function qwId(id){ return document.getElementById(id); }
  function qwErr(e){ return (e && (e.message || e.detail || e.error)) || String(e || "未知错误"); }
  function qwHint(text, ok){
    var e = qwId("setQuworkHint");
    if(e){ e.textContent = text || ""; e.style.color = ok ? "var(--good)" : "var(--bad)"; }
  }
  function qwMsg(text){ var e = qwId("quworkImportMsg"); if(e) e.textContent = text || ""; }
  function qwFillSettings(qw){
    if(!qw) return;
    var a = qwId("setQuworkEnabled"); if(a) a.checked = !!qw.enabled;
    var b = qwId("setQuworkAutoClaim"); if(b) b.checked = qw.credits_auto_claim !== false;
    var c = qwId("setQuworkMaxConcurrent"); if(c && qw.max_concurrent != null) c.value = qw.max_concurrent;
    var d = qwId("setQuworkTimeout"); if(d && qw.timeout_seconds != null) d.value = qw.timeout_seconds;
    var e = qwId("setQuworkStreamTimeout"); if(e && qw.stream_timeout_seconds != null) e.value = qw.stream_timeout_seconds;
    [["setQuworkBusyWait","busy_wait_seconds"],["setQuworkModelUnusableTTL","model_unusable_ttl_seconds"],
     ["setQuworkSoftCooldown","soft_cooldown_seconds"],["setQuworkErrCooldown","err_cooldown_seconds"],
     ["setQuworkErrThreshold","err_threshold"],["setQuworkRefreshSkew","refresh_skew_seconds"],
     ["setQuworkHourlyLimit","hourly_limit"]].forEach(function(pair){
      var el=qwId(pair[0]); if(el && qw[pair[1]]!=null) el.value=qw[pair[1]];
    });
    var ar=qwId("setQuworkAutoRefresh"); if(ar) ar.checked=qw.credits_auto_refresh!==false;
    var st = qwId("setQuworkState"); if(st) st.textContent = qw.enabled ? "已启用" : "未启用";
  }
  async function loadQuworkSettingsState(){
    try{ var r = await getJSON("/settings"); qwFillSettings(r && r.quwork); }catch(e){}
  }
  /* ---------- QuWork 账号区：共享筛选/列显隐/多选/分组/批量/逐项反馈 ---------- */
  var QW_CHECKIN_LABEL = {claimed: "已签到", already_claimed: "已签到", claimable: "待领取",
    wechat_required: "需绑微信", not_claimable: "不可领", claim_failed: "签到失败",
    error: "失败", unknown: "未知", exhausted: "已领完", sold_out: "已领完", no_stock: "已领完"};
  var QW_STATUS_LABEL = {disabled: "已停用", relogin: "需重新登录", cooling: "冷却中",
    reserve: "保留积分暂停", exhausted: "额度耗尽", error: "有错误", healthy: "可用",
    daily: "每日 Token 限额", credit: "每日积分限额", modellimit: "模型限额"};
  var QW_FILTERS = {query: "", status: "all", group: ""};
  var QW_USAGE_BY_ACCOUNT = {};
  var QW_USAGE_TODAY = {};
  var QW_PAGE = 1;
  var QW_PAGE_SIZE = 20;
  var QW_TOTAL_PAGES = 1;
  var QW_SELECTED = new Set();
  var QW_GROUP_MODE = false;
  try { QW_GROUP_MODE = localStorage.getItem("wb-quwork-group-view") === "group"; } catch(e){}
  var QW_GROUP_COLLAPSED = new Set();
  try {
    var qwcRaw = JSON.parse(localStorage.getItem("wb-quwork-group-collapsed") || "[]");
    if(Array.isArray(qwcRaw)) QW_GROUP_COLLAPSED = new Set(qwcRaw.map(String));
  } catch(e){}
  if(QW_GROUP_MODE && typeof SORT_DENY_TABLES !== "undefined"){ try { SORT_DENY_TABLES.add("quworkAccountsTable"); } catch(e){} }

  function qwEsc(v){
    return String(v == null ? "" : v).replace(/[&<>"']/g, function(ch){
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
    });
  }
  function qwFmt(n){ try { if(typeof fmt === "function") return fmt(n); } catch(e){} var x = Number(n); return isFinite(x) ? String(x) : "0"; }
  function qwFmtCompact(n){ try { if(typeof fmtCompact === "function") return fmtCompact(n); } catch(e){} return qwFmt(n); }
  function qwFmtCredits(n){ try { if(typeof fmtCredits === "function") return fmtCredits(n); } catch(e){} return n == null ? "—" : String(n); }
  function qwToast(msg, kind){ try { if(typeof toast === "function") toast(msg, kind || "ok"); } catch(e){} }
  function qwSummary(text, kind){
    var el = qwId("quworkActionSummary");
    if(!el) return;
    el.hidden = !text;
    el.textContent = text || "";
    el.style.color = kind === "bad" ? "var(--bad)" : (kind === "warn" ? "var(--warn)" : "var(--dim)");
  }
  function qwFindAccount(uid){
    var list = (QW_OVERVIEW && QW_OVERVIEW.accounts) || [];
    for(var i = 0; i < list.length; i++){
      if(list[i] && String(list[i].uid) === String(uid)) return list[i];
    }
    return null;
  }

  var quworkStateLabel = function(a){
    if(a && a.disabled) return "已停用";
    if(a && a.needs_relogin) return "需重新登录";
    if(a && a.cooling) return "冷却中";
    return "可用";
  };
  var quworkAccountStateKey = function(a){
    if(!a) return "healthy";
    if(a.disabled) return "disabled";
    if(a.needs_relogin) return "relogin";
    if(a.cooling) return "cooling";
    if(a.reserve_hit) return "reserve";
    if(a.credit_exhausted) return "exhausted";
    if(a.daily_limit_blocked) return "daily";
    if(a.credit_limit_reached) return "credit";
    if(a.blocked_models && a.blocked_models.length) return "modellimit";
    if(String(a.last_error || a.reason || "").trim()) return "error";
    return "healthy";
  };
  var quworkCheckinLabel = function(status){ return QW_CHECKIN_LABEL[String(status || "")] || ""; };
  function qwCheckinText(c){
    var status = String((c && c.status) || "");
    var msg = String((c && c.message) || "");
    var label = QW_CHECKIN_LABEL[status] || (c && c.ok ? "已签到" : (status || "失败"));
    if(status === "not_claimable" && /已领完|已领/.test(msg)) label = "已领完";
    return label;
  }

  function qwAccountMatchesFilters(a){
    if(!a) return false;
    var f = QW_FILTERS || {query: "", status: "all", group: ""};
    var q = String(f.query || "").trim().toLowerCase();
    if(q){
      var hay = [a.nickname, a.username, a.email, a.phone, a.note, a.group, a.uid, a.reason, a.last_error]
        .filter(function(x){ return x != null && x !== ""; }).join(" ").toLowerCase();
      if(hay.indexOf(q) < 0) return false;
    }
    var st = String(f.status || "all");
    if(st && st !== "all"){
      var key = quworkAccountStateKey(a);
      if(st === "healthy"){ if(key !== "healthy") return false; }
      else if(st === "error"){ if(key !== "error") return false; }
      else if(st === "exhausted"){ if(key !== "exhausted") return false; }
      else if(st !== key) return false;
    }
    if(f.group && String(a.group || "") !== f.group) return false;
    return true;
  }
  var quworkFilteredAccounts = function(ov){
    var src = ov || QW_OVERVIEW;
    var raw = (src && Array.isArray(src.accounts)) ? src.accounts : [];
    return raw.map(function(a, i){ return [a, i]; })
      .filter(function(pair){ return qwAccountMatchesFilters(pair[0]); })
      .sort(function(x, y){
        if(!!x[0].disabled !== !!y[0].disabled) return x[0].disabled ? 1 : -1;
        var wx = Number(x[0].weight || 1) || 1, wy = Number(y[0].weight || 1) || 1;
        if(wx !== wy) return wy - wx;
        return x[1] - y[1];
      })
      .map(function(pair){ return pair[0]; });
  };
  var quworkVisibleAccounts = function(){ return quworkFilteredAccounts(QW_OVERVIEW); };
  var quworkSelUids = function(){
    var visible = new Set(quworkVisibleAccounts().map(function(a){ return String(a.uid || ""); }).filter(Boolean));
    Array.from(QW_SELECTED).forEach(function(uid){ if(!visible.has(uid)) QW_SELECTED.delete(uid); });
    return Array.from(QW_SELECTED);
  };
  var quworkClearSelection = function(){ QW_SELECTED.clear(); qwUpdateSelectionUI(); };
  var quworkScopeUids = function(includeDisabled, ov){
    var picked = quworkSelUids();
    if(picked.length) return {uids: picked, selected: true};
    var visible = quworkFilteredAccounts(ov || QW_OVERVIEW);
    var uids = visible.filter(function(a){ return includeDisabled ? true : !a.disabled; })
      .map(function(a){ return String(a.uid || ""); }).filter(Boolean);
    return {uids: uids, selected: false};
  };
  var toggleQuworkSelection = function(box){
    var uid = box && ((box.dataset && box.dataset.uid) || (box.getAttribute && box.getAttribute("data-uid")) || "");
    uid = String(uid || "");
    if(!uid) return;
    if(box.checked) QW_SELECTED.add(uid); else QW_SELECTED.delete(uid);
    qwUpdateSelectionUI();
  };
  var toggleQuworkSelAll = function(box){
    var on = !!(box && box.checked);
    var allUids = quworkVisibleAccounts().map(function(a){ return String(a.uid || ""); }).filter(Boolean);
    if(!allUids.length) return;
    allUids.forEach(function(uid){ if(on) QW_SELECTED.add(uid); else QW_SELECTED.delete(uid); });
    if(typeof document.querySelectorAll === "function"){
      Array.prototype.forEach.call(document.querySelectorAll("#quworkAccounts input.quwork-sel"), function(el){ el.checked = on; });
    }
    qwUpdateSelectionUI();
    qwToast((on ? "已全选 " : "已取消全选 ") + allUids.length + " 个账号", "ok");
  };
  function qwUpdateSelectionUI(){
    var visibleUids = quworkVisibleAccounts().map(function(a){ return String(a.uid || ""); }).filter(Boolean);
    var n = quworkSelUids().length;
    [["btnQuworkProbe", "全员探测", "探测"], ["btnQuworkCheckin", "全员签到", "签到"],
     ["btnQuworkCredits", "刷新积分", "刷新积分"], ["btnQuworkTest", "测试", "测试"],
     ["btnQuworkKeepalive", "保活", "保活"], ["btnQuworkClearCooldown", "清冷却", "清冷却"],
     ["btnQuworkBulkEnable", "启用", "启用"], ["btnQuworkBulkDisable", "停用", "停用"],
     ["btnQuworkBulkDelete", "删除", "删除"]].forEach(function(item){
      var el = qwId(item[0]);
      if(!el) return;
      el.textContent = n ? (item[2] + " (" + n + ")") : item[1];
      if(el.classList) el.classList.toggle("has-selection", n > 0);
    });
    var all = qwId("quworkSelAll");
    if(all){
      var on = visibleUids.filter(function(u){ return QW_SELECTED.has(u); }).length;
      all.checked = !!visibleUids.length && on === visibleUids.length;
      all.indeterminate = on > 0 && on < visibleUids.length;
    }
  }

  var quworkFilterChange = function(key, value){
    var f = QW_FILTERS;
    if(key === "query" || key === "status" || key === "group") f[key] = String(value == null ? "" : value);
    QW_PAGE = 1;
    QW_SELECTED.clear();
    renderQuworkAccounts(QW_OVERVIEW);
  };
  var clearQuworkFilters = function(){
    QW_FILTERS.query = ""; QW_FILTERS.status = "all"; QW_FILTERS.group = "";
    var map = {quworkSearchFilter: "", quworkStatusFilter: "all", quworkGroupFilter: ""};
    Object.keys(map).forEach(function(id){ var el = qwId(id); if(el) el.value = map[id]; });
    QW_PAGE = 1;
    QW_SELECTED.clear();
    renderQuworkAccounts(QW_OVERVIEW);
  };
  function qwSaveGroupPrefs(){
    try {
      localStorage.setItem("wb-quwork-group-view", QW_GROUP_MODE ? "group" : "flat");
      localStorage.setItem("wb-quwork-group-collapsed", JSON.stringify(Array.from(QW_GROUP_COLLAPSED)));
    } catch(e){}
  }
  function qwSyncGroupButton(){
    var btn = qwId("btnQuworkGroupView");
    if(!btn) return;
    if(btn.classList) btn.classList.toggle("active", QW_GROUP_MODE);
    btn.setAttribute("aria-pressed", QW_GROUP_MODE ? "true" : "false");
    btn.textContent = QW_GROUP_MODE ? "平铺查看" : "按分组查看";
  }
  var toggleQuworkGroupView = function(){
    QW_GROUP_MODE = !QW_GROUP_MODE;
    try {
      if(typeof SORT_DENY_TABLES !== "undefined"){
        if(QW_GROUP_MODE) SORT_DENY_TABLES.add("quworkAccountsTable");
        else SORT_DENY_TABLES.delete("quworkAccountsTable");
      }
    } catch(e){}
    qwSaveGroupPrefs();
    QW_PAGE = 1;
    renderQuworkAccounts(QW_OVERVIEW);
  };
  var toggleQuworkGroupCollapse = function(name){
    name = String(name || "");
    if(QW_GROUP_COLLAPSED.has(name)) QW_GROUP_COLLAPSED.delete(name); else QW_GROUP_COLLAPSED.add(name);
    qwSaveGroupPrefs();
    renderQuworkAccounts(QW_OVERVIEW);
  };
  var quworkFocusGroup = function(name){
    QW_FILTERS.group = String(name || "");
    var sel = qwId("quworkGroupFilter"); if(sel) sel.value = QW_FILTERS.group;
    QW_PAGE = 1;
    renderQuworkAccounts(QW_OVERVIEW);
  };
  var quworkChangePage = function(delta){
    var next = QW_PAGE + delta;
    if(next < 1 || next > QW_TOTAL_PAGES) return;
    QW_PAGE = next;
    renderQuworkAccounts(QW_OVERVIEW);
  };
  var quworkGotoPage = function(p){
    p = Number(p);
    if(!(p >= 1 && p <= QW_TOTAL_PAGES) || p === QW_PAGE) return;
    QW_PAGE = p;
    renderQuworkAccounts(QW_OVERVIEW);
  };
  function qwPagerHtml(total){
    var pages = [];
    try { pages = (typeof generatePageList === "function") ? generatePageList(QW_PAGE, QW_TOTAL_PAGES) : [1]; } catch(e){ pages = [1]; }
    return '<div id="quworkPagination" style="display:flex;align-items:center;justify-content:space-between;margin-top:14px;padding-top:12px;border-top:1px solid var(--line);font-size:12px;color:var(--dim);flex-wrap:wrap;gap:8px">'
      + '<div id="quworkPageInfo">第 ' + QW_PAGE + ' / ' + QW_TOTAL_PAGES + ' 页 · 共 ' + qwFmt(total) + ' 个账号</div>'
      + '<div style="display:inline-flex;gap:5px;align-items:center">'
      +   '<button class="sec mini" id="btnQuworkPrev" onclick="QuWorkAccounts.changePage(-1)"' + (QW_PAGE <= 1 ? ' disabled' : '') + '>上一页</button>'
      +   '<div style="display:inline-flex;gap:3px;align-items:center">'
      +     pages.map(function(p){
              return p === "..." ? '<span style="color:var(--dim);padding:0 3px">…</span>'
                : '<button class="range-btn' + (p === QW_PAGE ? ' active' : '') + '" style="min-width:26px;padding:3px 6px;font-size:11px" onclick="QuWorkAccounts.gotoPage(' + p + ')">' + p + '</button>';
            }).join("")
      +   '</div>'
      +   '<button class="sec mini" id="btnQuworkNext" onclick="QuWorkAccounts.changePage(1)"' + (QW_PAGE >= QW_TOTAL_PAGES ? ' disabled' : '') + '>下一页</button>'
      + '</div></div>';
  }

  function qwSlotSelectHtml(a){
    var uidRaw = String(a.uid || "");
    var uidSafe = qwEsc(uidRaw.replace(/[^\w.@-]/g, ""));
    var current = String(a.proxy_slot || "");
    var slots = [];
    try { if(typeof PROXY_SLOTS !== "undefined" && Array.isArray(PROXY_SLOTS)) slots = PROXY_SLOTS; } catch(e){}
    if((!slots || !slots.length) && Array.isArray(window.PROXY_SLOTS)) slots = window.PROXY_SLOTS;
    var opts = ['<option value=""' + (current ? "" : " selected") + '>直连</option>'];
    var known = slots.some(function(s){ return String(s.id || "") === current; });
    if(current && !known) opts.push('<option value="' + qwEsc(current) + '" selected>已删除的槽位：' + qwEsc(current) + '</option>');
    slots.forEach(function(s){
      var id = String(s.id || "");
      opts.push('<option value="' + qwEsc(id) + '"' + (id === current ? " selected" : "") + '>' + qwEsc(s.label || s.name || id) + (s.enabled === false ? "（停用）" : "") + '</option>');
    });
    return '<select class="slot-select" title="账号级请求走的出口代理槽；直连=不使用代理" onchange="QuWorkAccounts.setProxy(&quot;' + uidSafe + '&quot;, this.value, this)">' + opts.join("") + '</select>';
  }
  function qwStatusCellHtml(a){
    var st = quworkAccountStateKey(a);
    var cls = st === "healthy" ? "ok" : (st === "disabled" ? "off" : (st === "error" ? "bad" : "warn"));
    var label = QW_STATUS_LABEL[st] || st;
    var err = String(a.last_error || a.reason || "").trim();
    var tip = st === "cooling" ? (a.until ? "冷却至 " + a.until : "冷却中")
      : (st === "error" ? err : (st === "reserve" ? "余额已降至保留积分阈值以下，暂停接单"
      : (st === "daily" ? "今日 Token 已达本地每日 Token 限额，本地 0 点后自动恢复"
      : (st === "credit" ? "今日积分已达本地每日积分限额，仅目录标 x0 的免费模型继续放行"
      : (st === "modellimit" ? "达到按模型每日 Token 限额：" + (a.blocked_models || []).join(", ") : "")))));
    var out = '<span class="badge ' + cls + ' mini"' + (tip ? ' title="' + qwEsc(tip) + '"' : '') + '>' + label + '</span>';
    if(a.tasks_enabled === false) out += ' <span class="badge s mini" title="自动任务已关闭">任务关</span>';
    var active = (a.active_concurrent != null) ? a.active_concurrent : 0;
    var max = (a.max_concurrent != null) ? a.max_concurrent : "—";
    out += '<div class="qw-conc" title="当前活动并发 / 单账号并发上限">并发 ' + qwEsc(active) + '/' + qwEsc(max) + '</div>';
    if(err) out += '<div class="qw-err" title="' + qwEsc(err) + '">' + qwEsc(err.slice(0, 80)) + '</div>';
    return out;
  }
  function qwCheckinCellHtml(a){
    var c = a && a.checkin;
    if(!c || typeof c !== "object"){
      return '<span style="color:var(--dim);font-size:11px">未签到</span>';
    }
    var status = String(c.status || "");
    var label = qwCheckinText(c);
    var tone = (status === "claimed" || status === "already_claimed" || c.ok === true) ? "ok"
      : ((status === "error" || status === "claim_failed") ? "bad" : "warn");
    var msg = String(c.message || "");
    var at = c.checked_at ? String(c.checked_at).replace("T", " ").slice(0, 16) : "";
    var pts = (c.points != null && Number(c.points) > 0) ? (" +" + c.points) : "";
    var out = '<span class="badge ' + tone + ' mini" title="' + qwEsc(msg || label) + '">' + qwEsc(label + pts) + '</span>';
    if(at) out += '<div class="mono qw-checkin-at">' + qwEsc(at) + '</div>';
    if(msg) out += '<div class="qw-checkin-msg" title="' + qwEsc(msg) + '">' + qwEsc(msg) + '</div>';
    return out;
  }
  function qwUsageInfo(a){
    var uid = String(a.uid || "");
    var map = QW_USAGE_BY_ACCOUNT;
    if(!map || !Object.keys(map).length){
      if(window.USAGE_BY_ACCOUNT && typeof window.USAGE_BY_ACCOUNT === "object") map = window.USAGE_BY_ACCOUNT;
      else { try { if(typeof USAGE_BY_ACCOUNT === "object" && USAGE_BY_ACCOUNT) map = USAGE_BY_ACCOUNT; } catch(e){} }
    }
    var todayMap = QW_USAGE_TODAY;
    if(!todayMap || !Object.keys(todayMap).length){
      if(window.USAGE_TODAY_BY_ACCOUNT && typeof window.USAGE_TODAY_BY_ACCOUNT === "object") todayMap = window.USAGE_TODAY_BY_ACCOUNT;
      else { try { if(typeof USAGE_TODAY_BY_ACCOUNT === "object" && USAGE_TODAY_BY_ACCOUNT) todayMap = USAGE_TODAY_BY_ACCOUNT; } catch(e){} }
    }
    var u = (map && map[uid]) || null;
    var t = (todayMap && todayMap[uid]) || null;
    var uTokens = Number((u && u.total_tokens) || 0) || 0;
    var uReq = Number((u && u.requests) || 0) || 0;
    var tTokens = Number((t && t.total_tokens) || 0) || 0;
    var tReq = Number((t && t.requests) || 0) || 0;
    function cell(tokens, reqs){
      return '<div class="acct-usage-stack"><div class="acct-usage-main"><b>' + qwEsc(qwFmtCompact(tokens)) + '</b><span class="acct-usage-unit">tok</span></div>'
        + '<div class="acct-usage-sub">' + qwEsc(qwFmt(reqs)) + ' 次</div></div>';
    }
    return {
      totalHtml: cell(uTokens, uReq), todayHtml: cell(tTokens, tReq),
      totalSort: uTokens, todaySort: tTokens,
      totalTip: "总请求 " + qwFmt(uReq) + " 次 · 总 Token " + qwFmt(uTokens),
      todayTip: "今日请求 " + qwFmt(tReq) + " 次 · 今日 Token " + qwFmt(tTokens)
    };
  }

  var quworkAccountRowHtml = function(a){
    var uidRaw = String(a.uid || "");
    var uid = qwEsc(uidRaw);
    var uidSafe = qwEsc(uidRaw.replace(/[^\w.@-]/g, ""));
    var name = qwEsc(a.nickname || a.username || uidRaw);
    var statusCell = qwStatusCellHtml(a);
    var checkinCell = qwCheckinCellHtml(a);
    var groupCell = a.group
      ? '<span class="note-chip has" title="点击编辑账号分组" onclick="QuWorkAccounts.editGroup(&quot;' + uidSafe + '&quot;)">' + qwEsc(a.group) + '</span>'
      : '<span class="note-chip" title="点击设置账号分组" onclick="QuWorkAccounts.editGroup(&quot;' + uidSafe + '&quot;)">+ 分组</span>';
    var deny = Array.isArray(a.disabled_models) ? a.disabled_models : [];
    var denyCell = deny.length
      ? '<span class="note-chip has acct-deny-chip" title="点击编辑禁用的模型" onclick="QuWorkAccounts.editDisabledModels(&quot;' + uidSafe + '&quot;)">' + qwEsc(deny.join(", ")) + '</span>'
      : '<span class="note-chip acct-deny-chip" title="点击设置该账号禁用的模型" onclick="QuWorkAccounts.editDisabledModels(&quot;' + uidSafe + '&quot;)">+ 禁用模型</span>';
    var noteCell = a.note
      ? '<span class="note-chip has" title="点击编辑备注" onclick="QuWorkAccounts.editNote(&quot;' + uidSafe + '&quot;)">' + qwEsc(a.note) + '</span>'
      : '<span class="note-chip" title="点击添加备注" onclick="QuWorkAccounts.editNote(&quot;' + uidSafe + '&quot;)">+ 备注</span>';
    var weight = Math.max(1, Math.min(100, Number(a.weight || 1) || 1));
    var weightOpts = "";
    for(var wi = 1; wi <= 10; wi++) weightOpts += '<option value="' + wi + '"' + (weight === wi ? " selected" : "") + '>' + wi + '</option>';
    if(weight > 10) weightOpts += '<option value="' + weight + '" selected>' + weight + '</option>';
    var rcVal = (a.reserve_credits !== null && a.reserve_credits !== undefined && a.reserve_credits !== "") ? Number(a.reserve_credits) : null;
    // 覆盖留空时显示设置里继承到的门槛（reserve_limit），0 才叫不保留。
    var rcInherited = Math.max(0, Number(a.reserve_limit || 0) || 0);
    var rcSort = rcVal !== null ? rcVal : rcInherited;
    var rcPlaceholder = rcVal !== null ? '' : (rcInherited > 0 ? String(rcInherited) : '不保留');
    var creditsHtml;
    if(a.credits && a.credits.remain != null){
      creditsHtml = '<div class="credit-stack"><div class="credit-main"><b>' + qwEsc(qwFmtCredits(a.credits.remain)) + '</b></div>'
        + '<div class="credit-meta"><span class="badge mini" style="cursor:pointer" onclick="QuWorkAccounts.creditsDetail(&quot;' + uidSafe + '&quot;)" title="查看只读积分明细">明细</span></div></div>';
    } else {
      creditsHtml = '<div class="credit-stack"><div class="credit-main"><span style="color:var(--dim)">未查询</span></div></div>';
    }
    var usage = qwUsageInfo(a);
    var checked = QW_SELECTED.has(uidRaw) ? ' checked' : '';
    var row1 = [
      a.disabled
        ? '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'enable\',\'' + uidSafe + '\',null,this)">启用</button>'
        : '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'disable\',\'' + uidSafe + '\',null,this)">停用</button>',
      '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'test\',\'' + uidSafe + '\',null,this)">测试</button>',
      '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'credits\',\'' + uidSafe + '\',null,this)">刷新积分</button>',
      '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'probe\',\'' + uidSafe + '\',null,this)">探测</button>',
      '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'checkin\',\'' + uidSafe + '\',null,this)">签到</button>'
    ];
    var row2 = [
      '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'clear-cooldown\',\'' + uidSafe + '\',null,this)">清冷却</button>',
      '<button class="sec mini" onclick="QuWorkAccounts.accountAction(\'tasks\',\'' + uidSafe + '\',' + (!a.tasks_enabled) + ',this)">' + (a.tasks_enabled ? '停任务' : '开任务') + '</button>',
      '<button class="sec mini a2-more-btn" aria-haspopup="menu" aria-label="更多账号操作" title="更多操作" onclick="a2OpenRowMenu(event, \'' + uidSafe + '\', \'quwork\')">更多</button>',
      '<button class="danger mini" onclick="QuWorkAccounts.accountAction(\'delete\',\'' + uidSafe + '\',null,this)">删除</button>'
    ];
    var actionsHtml = '<div class="acct-actions-col"><div class="acct-actions-row">' + row1.join('') + '</div><div class="acct-actions-row">' + row2.join('') + '</div></div>'
      + '<div class="a2-row-actions">'
      + '<button type="button" class="a2-switch-btn' + (!a.disabled ? ' is-on' : '') + '" role="switch" aria-checked="' + (!a.disabled ? 'true' : 'false') + '" onclick="QuWorkAccounts.accountAction(\'' + (a.disabled ? 'enable' : 'disable') + '\',\'' + uidSafe + '\',null,this)" title="' + (!a.disabled ? '点击停用账号' : '点击启用账号') + '" aria-label="' + (!a.disabled ? '停用账号' : '启用账号') + '"></button>'
      + '<button type="button" class="sec mini" onclick="QuWorkAccounts.accountAction(\'test\',\'' + uidSafe + '\',null,this)">测试</button>'
      + '<button type="button" class="sec mini a2-more-btn" aria-haspopup="menu" aria-expanded="false" aria-label="更多账号操作" title="更多操作" onclick="a2OpenRowMenu(event, \'' + uidSafe + '\', \'quwork\')">⋯</button>'
      + '</div>';
    return '<tr>'
      + '<td class="acct-check" style="text-align:center"><input type="checkbox" class="quwork-sel" data-uid="' + uidSafe + '"' + checked + ' onchange="QuWorkAccounts.toggleSelection(this)" onclick="event.stopPropagation()" title="勾选后批量操作只作用于这些账号"></td>'
      + '<td data-label="账号"><div class="acct-name-row"><span class="qw-acct-name" title="' + qwEsc(uidRaw) + '">' + name + '</span></div><div class="mono qw-acct-uid" title="UID：' + qwEsc(uidRaw) + '">' + uid + '</div></td>'
      + '<td data-label="分组" style="text-align:center">' + groupCell + '</td>'
      + '<td data-label="禁用模型" style="text-align:center">' + denyCell + '</td>'
      + '<td data-label="备注" style="text-align:center">' + noteCell + '</td>'
      + '<td data-label="状态" style="text-align:center">' + statusCell + '</td>'
      + '<td data-label="签到" style="text-align:center">' + checkinCell + '</td>'
      + '<td data-label="出口" style="text-align:center">' + qwSlotSelectHtml(a) + '</td>'
      + '<td data-label="权重" style="text-align:center;white-space:nowrap"><select class="mini-select" title="权重越高，新会话分发越优先" onchange="QuWorkAccounts.setWeight(&quot;' + uidSafe + '&quot;, this.value, this)">' + weightOpts + '</select></td>'
      + '<td data-label="保留积分" style="text-align:center;white-space:nowrap" data-sort="' + Number(rcSort) + '"><input type="number" class="acct-reserve-input" min="0" step="1" inputmode="numeric" value="' + (rcVal !== null ? qwEsc(String(rcVal)) : '') + '" placeholder="' + qwEsc(rcPlaceholder) + '" title="单账号保留积分覆盖：留空 = 继承全局/分版本设置；0 = 不保留（允许耗尽至 0）；正整数 = 余额降到该值及以下时暂停接单（免费模型除外）。" onchange="QuWorkAccounts.setReserve(&quot;' + uidSafe + '&quot;, this.value, this)"></td>'
      + '<td data-label="积分" style="text-align:center"' + (a.credits && a.credits.remain != null ? ' data-sort="' + Number(a.credits.remain) + '"' : '') + '>' + creditsHtml + '</td>'
      + '<td data-label="总用量" style="text-align:center" data-sort="' + usage.totalSort + '" title="' + qwEsc(usage.totalTip) + '">' + usage.totalHtml + '</td>'
      + '<td data-label="今日用量" style="text-align:center" data-sort="' + usage.todaySort + '" title="' + qwEsc(usage.todayTip) + '">' + usage.todayHtml + '</td>'
      + '<td class="acct-actions" data-label="操作" style="text-align:center;white-space:nowrap;vertical-align:middle">' + actionsHtml + '</td></tr>';
  };

  function qwGroupRowsHtml(list){
    var buckets = new Map();
    list.forEach(function(a){ var key = String((a && a.group) || "").trim(); if(!buckets.has(key)) buckets.set(key, []); buckets.get(key).push(a); });
    var names = Array.from(buckets.keys()).filter(Boolean).sort(function(a, b){ return a.localeCompare(b, "zh-Hans-CN"); });
    if(buckets.has("")) names.push("");
    return names.map(function(name){
      var rows = buckets.get(name) || [];
      var key = qwEsc(name || "");
      var label = qwEsc(name || "未分组");
      var enabled = rows.filter(function(a){ return !a.disabled; }).length;
      var collapsed = QW_GROUP_COLLAPSED.has(String(name || ""));
      var actions = name
        ? '<button class="sec mini" onclick="QuWorkAccounts.setGroupEnabled(&quot;' + key + '&quot;, true, this)">本组启用</button>'
          + '<button class="sec mini" onclick="QuWorkAccounts.setGroupEnabled(&quot;' + key + '&quot;, false, this)">本组停用</button>'
          + '<button class="sec mini" onclick="QuWorkAccounts.focusGroup(&quot;' + key + '&quot;)">只看此组</button>'
        : '<span class="acct-group-count">未归组的账号没有服务端分组，先给它们设一个分组</span>';
      var header = '<tr class="acct-group-row" data-group="' + key + '"><td colspan="14">'
        + '<div class="acct-group-head">'
        +   '<button type="button" class="acct-group-toggle" aria-expanded="' + (collapsed ? 'false' : 'true') + '" onclick="QuWorkAccounts.toggleGroupCollapse(&quot;' + key + '&quot;)">'
        +     '<span class="acct-group-caret" aria-hidden="true"></span><span>' + label + '</span>'
        +   '</button>'
        +   '<span class="acct-group-count">' + rows.length + ' 个，启用 ' + enabled + ' 个</span>'
        +   '<span class="acct-group-actions">' + actions + '</span>'
        + '</div></td></tr>';
      return header + (collapsed ? "" : rows.map(quworkAccountRowHtml).join(""));
    }).join("");
  }

  var renderQuworkAccounts = function(r){
    var box = qwId("quworkAccounts");
    if(!box) return;
    r = r || QW_OVERVIEW || {};
    if(QW_OVERVIEW == null) QW_OVERVIEW = r;
    var allAccounts = (r && Array.isArray(r.accounts)) ? r.accounts : [];
    var groupSelect = qwId("quworkGroupFilter");
    if(groupSelect){
      var groups = [];
      allAccounts.forEach(function(a){ var g = String((a && a.group) || ""); if(g && groups.indexOf(g) < 0) groups.push(g); });
      groups.sort();
      var current = String((QW_FILTERS && QW_FILTERS.group) || "");
      groupSelect.innerHTML = '<option value="">全部分组</option>' + groups.map(function(g){ return '<option value="' + qwEsc(g) + '">' + qwEsc(g) + '</option>'; }).join("");
      groupSelect.value = groups.indexOf(current) >= 0 ? current : "";
      if(groupSelect.value !== current) QW_FILTERS.group = "";
    }
    var list = quworkFilteredAccounts(r);
    var usable = list.filter(function(a){ return !a.disabled; }).length;
    var filterCount = qwId("quworkFilterCount");
    if(filterCount) filterCount.textContent = "显示 " + list.length + " / " + allAccounts.length + " 个账号";
    var count = qwId("quworkAcctCount");
    if(count) count.textContent = list.length ? ("QuWork · 启用 " + usable + "/" + list.length) : "";
    if(!allAccounts.length){
      QW_SELECTED.clear();
      box.innerHTML = '<div style="padding:24px;text-align:center;color:var(--dim)">还没有 QuWork 账号。点「手机号登录」或「微信扫码登录」开始，或展开「导入账号」粘贴网页登录态 JSON。</div>';
      qwUpdateSelectionUI(); qwSyncGroupButton();
      return;
    }
    if(!list.length){
      QW_SELECTED.clear();
      box.innerHTML = '<div class="console-filter-empty"><span>没有符合当前条件的账号</span><button type="button" class="sec mini" onclick="QuWorkAccounts.clearFilters()">清除筛选</button></div>';
      qwUpdateSelectionUI(); qwSyncGroupButton();
      return;
    }
    QW_TOTAL_PAGES = QW_GROUP_MODE ? 1 : Math.max(1, Math.ceil(list.length / QW_PAGE_SIZE));
    if(QW_PAGE > QW_TOTAL_PAGES) QW_PAGE = QW_TOTAL_PAGES;
    if(QW_PAGE < 1) QW_PAGE = 1;
    function tableHtml(body){
      return '<div class="table-wrap"><table id="quworkAccountsTable" class="data-cards account-cards"><colgroup>'
        + '<col class="qw-check"><col class="qw-name"><col class="qw-group"><col class="qw-deny"><col class="qw-note"><col class="qw-status"><col class="qw-checkin"><col class="qw-egress"><col class="qw-weight"><col class="qw-reserve"><col class="qw-credits"><col class="qw-usage"><col class="qw-today"><col class="qw-actions">'
        + '</colgroup><thead><tr>'
        + '<th class="acct-check" style="text-align:center"><input type="checkbox" id="quworkSelAll" onchange="QuWorkAccounts.toggleSelAll(this)" title="全选 / 取消全选当前列表"></th>'
        + '<th>账号</th>'
        + '<th style="text-align:center">分组</th>'
        + '<th style="text-align:center">禁用模型</th>'
        + '<th style="text-align:center">备注</th>'
        + '<th style="text-align:center">状态</th>'
        + '<th style="text-align:center" title="每日签到状态、时间与上游原文">签到</th>'
        + '<th style="text-align:center">出口</th>'
        + '<th style="text-align:center">权重</th>'
        + '<th style="text-align:center">保留积分</th>'
        + '<th style="text-align:center">积分</th>'
        + '<th style="text-align:center" title="历史累计 Token · 请求数">总用量</th>'
        + '<th style="text-align:center" title="今日（本地 0 点起）Token · 请求数">今日用量</th>'
        + '<th style="text-align:center">操作</th>'
        + '</tr></thead><tbody>' + body + '</tbody></table></div>';
    }
    var pager = (!QW_GROUP_MODE && QW_TOTAL_PAGES > 1) ? qwPagerHtml(list.length) : "";
    var lo = (QW_PAGE - 1) * QW_PAGE_SIZE;
    if(QW_GROUP_MODE){
      box.innerHTML = tableHtml(qwGroupRowsHtml(list)) + pager;
    } else {
      box.innerHTML = tableHtml(list.slice(lo, lo + QW_PAGE_SIZE).map(quworkAccountRowHtml).join("")) + pager;
      try { if(typeof applyTableSort === "function") applyTableSort("quworkAccountsTable"); } catch(e){}
    }
    qwUpdateSelectionUI();
    qwSyncGroupButton();
    try { if(typeof window.initAcctColResize === "function") window.initAcctColResize("quwork"); } catch(e){}
  };

  var qwBound = false;
  function qwBindAccounts(){
    var box = qwId("quworkAccounts");
    if(!box || qwBound) return;
    qwBound = true;
  }

  var loadQuworkOverview = async function(force){
    var box = qwId("quworkAccounts");
    try{
      var usageReq = (typeof getJSON === "function")
        ? getJSON("/usage/by-account", (typeof POLL_READ !== "undefined" ? POLL_READ : undefined)).catch(function(){ return null; })
        : Promise.resolve(null);
      var slotsReq = (typeof window.loadProxySlots === "function")
        ? Promise.resolve(window.loadProxySlots()).catch(function(){})
        : Promise.resolve();
      var pair = await Promise.all([getJSON("/quwork/overview"), usageReq, slotsReq]);
      var r = pair[0], byAcct = pair[1];
      if(byAcct && Array.isArray(byAcct.accounts)){
        var map = {};
        byAcct.accounts.forEach(function(item){ if(item && item.account != null) map[String(item.account)] = item; });
        QW_USAGE_BY_ACCOUNT = map;
        QW_USAGE_TODAY = (byAcct.today && typeof byAcct.today === "object") ? byAcct.today : {};
      }
      QW_OVERVIEW = r;
      var list = (r && r.accounts) || [];
      var cnt = qwId("quworkAcctCount");
      if(cnt) cnt.textContent = list.length
        ? ("QuWork · 启用 " + list.filter(function(a){ return !a.disabled; }).length + "/" + list.length) : "";
      renderQuworkAccounts(r);
      if(typeof window.updateUI === "function") window.updateUI();
      return r;
    }catch(e){
      if(box) box.innerHTML = '<div style="padding:18px;color:var(--bad)">' + qwEsc(qwErr(e)) + '</div>';
      return null;
    }
  };

  function qwNoScope(label){
    var text = label + "：当前没有可操作的 QuWork 账号（可先清除筛选或勾选账号）";
    qwSummary(text, "warn");
    qwToast(text, "warn");
  }
  function qwCreditsResults(uids, r){
    var refreshed = (r && Array.isArray(r.refreshed)) ? r.refreshed.map(String) : [];
    var okSet = new Set(refreshed);
    var errMap = {};
    var errs = (r && Array.isArray(r.errors)) ? r.errors : [];
    errs.forEach(function(e){
      if(e && typeof e === "object" && e.uid != null) errMap[String(e.uid)] = String(e.error || e.message || "刷新失败");
      else if(e != null) errMap[""] = String((e && (e.error || e.message)) || e);
    });
    var results = uids.map(function(uid){
      uid = String(uid);
      if(okSet.has(uid)) return {uid: uid, ok: true, status: "refreshed", message: "积分已刷新"};
      if(errMap[uid] != null) return {uid: uid, ok: false, status: "error", message: errMap[uid]};
      if(errMap[""] != null) return {uid: uid, ok: false, status: "error", message: errMap[""]};
      return {uid: uid, ok: false, status: "skipped", message: "未刷新（已停用或未处理）"};
    });
    errs.forEach(function(e){
      if(e && typeof e === "object" && e.uid != null && uids.map(String).indexOf(String(e.uid)) < 0)
        results.push({uid: String(e.uid), ok: false, status: "error", message: String(e.error || e.message || "刷新失败")});
    });
    if(r && r.ok === false && !errs.length && !refreshed.length){
      results = uids.map(function(uid){ return {uid: String(uid), ok: false, status: "error", message: "刷新失败"}; });
    }
    return results;
  }
  function qwReport(actionLabel, results, opts){
    opts = opts || {};
    var list = Array.isArray(results) ? results : [];
    var counts = {}, lines = [];
    var hardFail = 0, anyOk = 0;
    list.forEach(function(r){
      r = r || {};
      var uid = String(r.uid || "");
      var acct = qwFindAccount(uid);
      var who = (acct && (acct.nickname || acct.username)) || uid.slice(0, 8) || "未知账号";
      var st = String(r.status || "");
      var msg = String(r.message || "");
      var label = "";
      if(opts.kind === "checkin") label = qwCheckinText(r);
      else if(opts.kind === "credits") label = st === "refreshed" ? "已刷新" : (st === "skipped" ? "未刷新" : "失败");
      else label = r.ok ? "成功" : "失败";
      if(opts.kind === "checkin"){
        if(st === "claimed" || st === "already_claimed" || r.ok === true) anyOk++;
        if(st === "error" || st === "claim_failed" || st === "unknown" || st === "") hardFail++;
      } else {
        if(r.ok) anyOk++; else hardFail++;
      }
      counts[label] = (counts[label] || 0) + 1;
      var detail = msg && msg !== label ? ("（" + msg + "）") : "";
      if(opts.kind === "checkin" && st === "claimed" && r.points != null){
        detail = "（+" + r.points + " 积分" + (msg ? " · " + msg : "") + "）";
      }
      lines.push(who + "：" + label + detail);
    });
    var parts = Object.keys(counts).map(function(k){ return k + " " + counts[k]; });
    var head = actionLabel + " 共 " + list.length + " 个" + (parts.length ? " · " + parts.join(" / ") : "");
    var text = !list.length ? (actionLabel + "：没有返回结果") : (head + (lines.length ? "\n" + lines.join("；") : ""));
    var kind = hardFail ? (anyOk ? "warn" : "bad") : (anyOk ? "ok" : "warn");
    qwSummary(text, kind);
    var toastText = head;
    if(lines.length) toastText += " — " + lines.slice(0, 3).join("；") + (lines.length > 3 ? "；…" : "");
    qwToast(toastText, kind);
    return {text: text, kind: kind};
  }

  async function quworkProbeAll(btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids();
    if(!scope.uids.length){ qwNoScope("全员探测"); return; }
    if(btn) btn.disabled = true;
    try{
      var r = await postJSON("/quwork/accounts/probe", {uids: scope.uids});
      var results = (r && Array.isArray(r.results)) ? r.results : [];
      if(!results.length && r && r.ok === false) throw new Error(qwErr(r));
      if(!results.length) results = scope.uids.map(function(uid){ return {uid: uid, ok: false, status: "unknown", message: "未返回探测结果"}; });
      qwReport("全员探测", results, {kind: "checkin"});
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("全员探测失败：" + qwErr(e), "bad");
      qwToast("全员探测失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  }

  var quworkCheckinAll = async function(btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids();
    if(!scope.uids.length){ qwNoScope("全员签到"); return; }
    if(btn) btn.disabled = true;
    try{
      var r = await postJSON("/quwork/accounts/checkin", {uids: scope.uids});
      var results = (r && Array.isArray(r.results)) ? r.results : [];
      if(!results.length && r && r.ok === false) throw new Error(qwErr(r));
      if(!results.length) results = scope.uids.map(function(uid){ return {uid: uid, ok: false, status: "unknown", message: "未返回签到结果"}; });
      qwReport("全员签到", results, {kind: "checkin"});
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("全员签到失败：" + qwErr(e), "bad");
      qwToast("全员签到失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  };

  var refreshQuworkCredits = async function(btn, onlyUids){
    if(btn && btn.disabled) return;
    var scope = (Array.isArray(onlyUids) && onlyUids.length)
      ? {uids: onlyUids.map(String), selected: true}
      : quworkScopeUids();
    if(!scope.uids.length){ qwNoScope("刷新积分"); return; }
    if(btn) btn.disabled = true;
    try{
      var r = await postJSON("/quwork/credits/refresh", {uids: scope.uids});
      var results = qwCreditsResults(scope.uids, r);
      var anyRefreshed = results.some(function(x){ return x.status === "refreshed"; });
      var anyError = results.some(function(x){ return x.status === "error"; });
      if(!anyRefreshed && !anyError){
        var zeroText = "刷新积分：0 个刷新成功（共 " + results.length + " 个；所选账号已停用或后端没有可刷新的账号）";
        qwSummary(zeroText, "warn");
        qwToast(zeroText, "warn");
      } else {
        qwReport("刷新积分", results, {kind: "credits"});
      }
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("刷新积分失败：" + qwErr(e), "bad");
      qwToast("刷新积分失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  };

  async function quworkTestAll(btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids();
    if(!scope.uids.length){ qwNoScope("批量测试"); return; }
    if(btn) btn.disabled = true;
    var results = [];
    try{
      for(var i = 0; i < scope.uids.length; i++){
        var uid = scope.uids[i];
        try{
          var qwTestModel = document.getElementById("autoQuworkTestModel");
          var qwTestPayload = {uid: uid};
          if(qwTestModel && String(qwTestModel.value || "").trim()) qwTestPayload.model = String(qwTestModel.value).trim();
          var r = await postJSON("/quwork/accounts/test", qwTestPayload);
          results.push({uid: uid, ok: !!(r && r.ok), status: (r && r.ok) ? "ok" : "error", message: (r && r.message) || (r && r.ok ? "连接正常" : "测试失败")});
        }catch(e){
          results.push({uid: uid, ok: false, status: "error", message: qwErr(e)});
        }
      }
      qwReport("批量测试", results, {kind: "test"});
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("批量测试失败：" + qwErr(e), "bad");
      qwToast("批量测试失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  }

  async function quworkKeepalive(btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids();
    if(!scope.uids.length){ qwNoScope("保活"); return; }
    if(btn) btn.disabled = true;
    try{
      var r = await postJSON("/quwork/keepalive", {uids: scope.uids});
      var refreshed = Number((r && r.refreshed) || 0) || 0;
      var text = "保活完成：共 " + scope.uids.length + " 个，续期 " + refreshed + " 个" + (refreshed ? "" : "（无需续期或已是最新）");
      qwSummary(text, refreshed ? "ok" : "warn");
      qwToast(text, refreshed ? "ok" : "warn");
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("保活失败：" + qwErr(e), "bad");
      qwToast("保活失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  }

  async function quworkClearCooldownAll(btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids();
    if(!scope.uids.length){ qwNoScope("批量清冷却"); return; }
    if(btn) btn.disabled = true;
    var results = [];
    try{
      for(var i = 0; i < scope.uids.length; i++){
        var uid = scope.uids[i];
        try{
          var r = await postJSON("/quwork/accounts/clear-cooldown", {uid: uid});
          var ok = !(r && r.ok === false);
          results.push({uid: uid, ok: ok, status: ok ? "ok" : "error", message: (r && r.message) || (ok ? "已清冷却" : "清除失败")});
        }catch(e){
          results.push({uid: uid, ok: false, status: "error", message: qwErr(e)});
        }
      }
      qwReport("批量清冷却", results, {kind: "generic"});
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("批量清冷却失败：" + qwErr(e), "bad");
      qwToast("批量清冷却失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  }

  async function quworkSetAll(enable, btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids(true);
    if(!scope.uids.length){ qwNoScope(enable ? "批量启用" : "批量停用"); return; }
    if(btn) btn.disabled = true;
    try{
      await postJSON("/quwork/accounts/set-all", {enabled: !!enable, uids: scope.uids});
      qwReport(enable ? "批量启用" : "批量停用", scope.uids.map(function(uid){ return {uid: uid, ok: true, status: "ok", message: enable ? "已启用" : "已停用"}; }), {kind: "generic"});
      QW_SELECTED.clear();
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary((enable ? "批量启用" : "批量停用") + "失败：" + qwErr(e), "bad");
      qwToast((enable ? "批量启用" : "批量停用") + "失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  }

  var quworkDeleteSelected = async function(btn){
    if(btn && btn.disabled) return;
    var scope = quworkScopeUids(true);
    if(!scope.uids.length){ qwNoScope("批量删除"); return; }
    var msg = "删除 " + scope.uids.length + " 个 QuWork 账号？\n\n会删除凭据并移出账号池，不可恢复。";
    var ok = (typeof wbConfirm === "function") ? await wbConfirm(msg)
      : ((typeof confirm === "function") ? confirm(msg) : true);
    if(!ok) return;
    if(btn) btn.disabled = true;
    try{
      await postJSON("/quwork/accounts/delete-batch", {uids: scope.uids});
      qwReport("批量删除", scope.uids.map(function(uid){ return {uid: uid, ok: true, status: "ok", message: "已删除"}; }), {kind: "generic"});
      QW_SELECTED.clear();
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("批量删除失败：" + qwErr(e), "bad");
      qwToast("批量删除失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  };

  var quworkSetGroupEnabled = async function(name, enable, btn){
    var group = String(name || "").trim();
    if(!group) return;
    var ov = QW_OVERVIEW || {};
    var uids = ((ov.accounts) || []).filter(function(a){ return String((a && a.group) || "").trim() === group; })
      .map(function(a){ return String(a.uid || ""); }).filter(Boolean);
    if(!uids.length){ qwToast("分组里没有账号", "warn"); return; }
    if(btn) btn.disabled = true;
    try{
      await postJSON("/quwork/accounts/set-all", {enabled: !!enable, uids: uids});
      qwReport((enable ? "启用分组 " : "停用分组 ") + group, uids.map(function(uid){ return {uid: uid, ok: true, status: "ok", message: enable ? "已启用" : "已停用"}; }), {kind: "generic"});
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("分组操作失败：" + qwErr(e), "bad");
      qwToast("分组操作失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  };

  var quworkAccountAction = async function(act, uid, extra, btn){
    act = String(act || ""); uid = String(uid || "");
    if(!act || !uid) return;
    if(act === "credits") return refreshQuworkCredits(btn, [uid]);
    if(act === "delete"){
      var acct = qwFindAccount(uid);
      var who = (acct && (acct.nickname || acct.username)) ? ((acct.nickname || acct.username) + " (" + uid + ")") : uid;
      var msg = "删除 QuWork 账号 " + who + "？\n\n会删除凭据并移出账号池，不可恢复。";
      var ok = (typeof wbConfirm === "function") ? await wbConfirm(msg)
        : ((typeof confirm === "function") ? confirm(msg) : true);
      if(!ok) return;
    }
    if(btn) btn.disabled = true;
    try{
      var r;
      if(act === "enable" || act === "disable"){
        r = act === "enable"
          ? await postJSON("/quwork/accounts/enable", {uid: uid})
          : await postJSON("/quwork/accounts/disable", {uid: uid});
        qwReport(act === "enable" ? "启用账号" : "停用账号", [{uid: uid, ok: !(r && r.ok === false), status: (r && r.ok === false) ? "error" : "ok", message: act === "enable" ? "已启用" : "已停用"}], {kind: "generic"});
      } else if(act === "delete"){
        r = await postJSON("/quwork/accounts/delete", {uid: uid});
        qwReport("删除账号", [{uid: uid, ok: !(r && r.ok === false), status: (r && r.ok === false) ? "error" : "ok", message: "已删除"}], {kind: "generic"});
      } else if(act === "test"){
        var qwTestModel = document.getElementById("autoQuworkTestModel");
        var qwTestPayload = {uid: uid};
        if(qwTestModel && String(qwTestModel.value || "").trim()) qwTestPayload.model = String(qwTestModel.value).trim();
        r = await postJSON("/quwork/accounts/test", qwTestPayload);
        qwReport("账号测试", [{uid: uid, ok: !!(r && r.ok), status: (r && r.ok) ? "ok" : "error", message: (r && r.message) || (r && r.ok ? "连接正常" : "测试失败")}], {kind: "test"});
      } else if(act === "probe" || act === "checkin"){
        r = await postJSON("/quwork/accounts/" + act, {uid: uid});
        var results = (r && Array.isArray(r.results) && r.results.length) ? r.results : [{uid: uid, ok: false, status: "unknown", message: "未返回结果"}];
        qwReport(act === "probe" ? "每日积分探测" : "立即签到", results, {kind: "checkin"});
      } else if(act === "clear-cooldown"){
        r = await postJSON("/quwork/accounts/clear-cooldown", {uid: uid});
        qwReport("清除冷却", [{uid: uid, ok: !(r && r.ok === false), status: (r && r.ok === false) ? "error" : "ok", message: (r && r.message) || "已清冷却"}], {kind: "generic"});
      } else if(act === "tasks"){
        var enabled = !!extra;
        r = await postJSON("/quwork/accounts/tasks", {uid: uid, enabled: enabled});
        qwReport(enabled ? "开启自动任务" : "关闭自动任务", [{uid: uid, ok: !(r && r.ok === false), status: (r && r.ok === false) ? "error" : "ok", message: enabled ? "任务已开启" : "任务已关闭"}], {kind: "generic"});
      } else if(act === "disabled-models"){
        var denyList = Array.isArray(extra) ? extra : [];
        r = await postJSON("/quwork/accounts/disabled-models", {uid: uid, models: denyList});
        qwReport("禁用模型", [{uid: uid, ok: !(r && r.ok === false), status: (r && r.ok === false) ? "error" : "ok", message: denyList.length ? ("已禁用 " + denyList.length + " 个模型") : "不限制模型"}], {kind: "generic"});
      } else if(act === "group" || act === "note"){
        var payload = {uid: uid};
        payload[act] = String(extra == null ? "" : extra);
        r = await postJSON("/quwork/accounts/" + act, payload);
        qwReport(act === "group" ? "保存分组" : "保存备注", [{uid: uid, ok: !(r && r.ok === false), status: (r && r.ok === false) ? "error" : "ok", message: act === "group" ? ("分组：" + (payload.group || "已清空")) : "备注已保存"}], {kind: "generic"});
      } else {
        throw new Error("不支持的操作：" + act);
      }
      await loadQuworkOverview(true);
    }catch(e){
      qwSummary("操作失败：" + qwErr(e), "bad");
      qwToast("操作失败：" + qwErr(e), "bad");
    }finally{ if(btn) btn.disabled = false; }
  };

  var quworkSetProxy = async function(uid, slotId, el){
    uid = String(uid || ""); slotId = String(slotId || "");
    if(el) el.disabled = true;
    try{
      var r = await postJSON("/quwork/accounts/proxy-slot", {uid: uid, slot_id: slotId});
      var text = "出口已更新：" + (slotId || "直连") + (r && r.proxy_slot ? ("（" + r.proxy_slot + "）") : "");
      qwToast(text, "ok");
      qwSummary(text, "ok");
      await loadQuworkOverview(true);
    }catch(e){
      qwToast("出口更新失败: " + qwErr(e), "bad");
      qwSummary("出口更新失败：" + qwErr(e), "bad");
    }finally{ if(el) el.disabled = false; }
  };

  var quworkSetWeight = async function(uid, value, el){
    var weight = Math.max(1, Math.min(100, parseInt(value, 10) || 1));
    if(el) el.disabled = true;
    try{
      await postJSON("/quwork/accounts/weight", {uid: String(uid || ""), weight: weight});
      qwToast("权重已更新为 " + weight, "ok");
      qwSummary("权重已更新：" + String(uid || "").slice(0, 8) + " → " + weight, "ok");
      await loadQuworkOverview(true);
    }catch(e){
      qwToast("权重更新失败: " + qwErr(e), "bad");
      qwSummary("权重更新失败：" + qwErr(e), "bad");
    }finally{ if(el) el.disabled = false; }
  };

  var quworkSetReserve = async function(uid, value, el){
    var raw = String(value == null ? "" : value).trim();
    var num = raw === "" ? null : Number(raw);
    if(num !== null && (!isFinite(num) || num < 0)){
      qwToast("保留积分必须为非负数字或留空", "bad");
      qwSummary("保留积分必须为非负数字或留空", "bad");
      if(el) el.value = "";
      return;
    }
    if(el) el.disabled = true;
    try{
      await postJSON("/quwork/accounts/reserve-credits", {uid: String(uid || ""), reserve_credits: num});
      var text = num === null ? "已清除单账号保留积分" : ("保留积分已设为 " + num);
      qwToast(text, "ok");
      qwSummary(text + "：" + String(uid || "").slice(0, 8), "ok");
      await loadQuworkOverview(true);
    }catch(e){
      qwToast("保存失败: " + qwErr(e), "bad");
      qwSummary("保留积分保存失败：" + qwErr(e), "bad");
    }finally{ if(el) el.disabled = false; }
  };

  var quworkEditGroup = async function(uid){
    var acct = qwFindAccount(uid) || {};
    var v = (typeof wbPrompt === "function") ? await wbPrompt("账号分组（留空取消分组）", acct.group || "")
      : ((typeof prompt === "function") ? prompt("账号分组（留空取消分组）", acct.group || "") : null);
    if(v === null || v === undefined) return;
    return quworkAccountAction("group", uid, String(v).trim());
  };
  var quworkEditNote = async function(uid){
    var acct = qwFindAccount(uid) || {};
    var v = (typeof wbPrompt === "function") ? await wbPrompt("备注", acct.note || "")
      : ((typeof prompt === "function") ? prompt("备注", acct.note || "") : null);
    if(v === null || v === undefined) return;
    return quworkAccountAction("note", uid, String(v));
  };

  var quworkEditDisabledModels = async function(uid){
    var cur = qwFindAccount(uid);
    if(!cur) return;
    var models = [];
    try{
      var r = await getJSON("/v1/models?realm=quwork");
      models = ((r && r.data) || []).map(function(m){ return m && m.id; }).filter(Boolean);
    }catch(e){}
    models = Array.from(new Set(models)).sort();
    if(!models.length){
      var curList = (cur.disabled_models || []).join(", ");
      var typed = (typeof wbPrompt === "function")
        ? await wbPrompt("QuWork 模型清单读取失败。可输入要禁用的模型 ID（逗号分隔，留空=不限制）", curList)
        : null;
      if(typed === null || typed === undefined) return;
      var denyTyped = String(typed).split(/[,;\s]+/).map(function(s){ return s.trim(); }).filter(Boolean);
      return quworkAccountAction("disabled-models", uid, denyTyped);
    }
    var denied = new Set((cur.disabled_models || []).map(function(m){ return String(m).toLowerCase(); }));
    var picked = new Set(models.filter(function(m){ return !denied.has(String(m).toLowerCase()); }));
    var nick = qwEsc(cur.nickname || cur.username || String(uid).slice(0, 8));
    var mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.style.display = "flex";
    mask.innerHTML = '<div class="modal" role="dialog" aria-modal="true" style="width:min(560px,100%)">'
      + '<div class="modal-hd"><h2>启用模型 · ' + nick + '</h2>'
      +   '<button class="modal-x" aria-label="关闭">×</button></div>'
      + '<div class="modal-bd">'
      +   '<div style="font-size:12px;color:var(--dim);line-height:1.7;margin-bottom:10px">'
      +     '取消勾选的模型<b>不再派给这个 QuWork 账号</b>，请求会自动落到池子里其他账号；其余模型不受影响。'
      +   '</div>'
      +   '<div id="qwDmList" style="max-height:46vh;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:4px 10px"></div>'
      +   '<div style="display:flex;align-items:center;gap:8px;margin-top:12px">'
      +     '<button class="sec" id="qwDmAll">全选</button>'
      +     '<button class="sec" id="qwDmNone">全不选</button>'
      +     '<span style="flex:1"></span><span id="qwDmCount" style="font-size:12px"></span>'
      +   '</div>'
      + '</div>'
      + '<div class="modal-ft">'
      +   '<button class="sec" id="qwDmCancel">取消</button>'
      +   '<button id="qwDmSave">保存</button>'
      + '</div></div>';
    var listEm = mask.querySelector("#qwDmList");
    var countEm = mask.querySelector("#qwDmCount");
    listEm.innerHTML = models.map(function(m){
      return '<label style="display:flex;align-items:center;gap:8px;padding:5px 2px;cursor:pointer;font-size:13px">'
        + '<input type="checkbox" data-model="' + qwEsc(m) + '"' + (picked.has(m) ? " checked" : "") + '>'
        + '<span class="mono">' + qwEsc(m) + '</span></label>';
    }).join("");
    function updateCount(){
      var off = models.length - picked.size;
      countEm.textContent = off ? ("将禁用 " + off + " 个") : "不限制";
      countEm.style.color = off ? "var(--warn)" : "var(--dim)";
    }
    updateCount();
    listEm.addEventListener("change", function(ev){
      var box = ev.target;
      if(!box || box.type !== "checkbox") return;
      if(box.checked) picked.add(box.getAttribute("data-model")); else picked.delete(box.getAttribute("data-model"));
      updateCount();
    });
    function setAll(on){
      picked.clear();
      if(on) models.forEach(function(m){ picked.add(m); });
      listEm.querySelectorAll("input[type=checkbox]").forEach(function(b){ b.checked = on; });
      updateCount();
    }
    mask.querySelector("#qwDmAll").onclick = function(){ setAll(true); };
    mask.querySelector("#qwDmNone").onclick = function(){ setAll(false); };
    function close(){ mask.remove(); }
    mask.querySelector(".modal-x").onclick = close;
    mask.querySelector("#qwDmCancel").onclick = close;
    mask.addEventListener("click", function(ev){ if(ev.target === mask) close(); });
    mask.querySelector("#qwDmSave").onclick = async function(){
      var denyList = models.filter(function(m){ return !picked.has(m); });
      close();
      await quworkAccountAction("disabled-models", uid, denyList);
    };
    document.body.appendChild(mask);
  };

  var _qwCreditsSeq = 0;
  var _qwCreditsUid = "";
  var _qwCreditsCacheUid = "";
  var _qwUsage = {type: 0, page: 1, page_size: 10, preset: "30d",
    start_date: "", end_date: "", start_timestamp: 0, end_timestamp: 0};
  function qwCreditDetailText(v){ return v == null || v === "" ? "—" : qwEsc(qwFmtCredits(v)); }
  function qwUsageDate(d){
    function pad(n){ return n < 10 ? "0" + n : String(n); }
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }
  function qwUsageRange(preset){
    var now = new Date();
    var end = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var days = preset === "today" ? 0 : (preset === "7d" ? 6 : 29);
    var start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - days);
    var next = new Date(end.getFullYear(), end.getMonth(), end.getDate() + 1);
    return {preset: preset === "today" || preset === "7d" ? preset : "30d",
      start_date: qwUsageDate(start), end_date: qwUsageDate(end),
      start_timestamp: Math.floor(start.getTime() / 1000),
      end_timestamp: Math.floor(next.getTime() / 1000) - 1};
  }
  function qwUsageReset(){
    var range = qwUsageRange("30d");
    _qwUsage = {type: 0, page: 1, page_size: 10, preset: range.preset,
      start_date: range.start_date, end_date: range.end_date,
      start_timestamp: range.start_timestamp, end_timestamp: range.end_timestamp};
  }
  qwUsageReset();
  function qwUsageTime(ts){
    var date = new Date(Number(ts) * 1000);
    if(isNaN(date.getTime())) return "—";
    function pad(n){ return n < 10 ? "0" + n : String(n); }
    return date.getFullYear() + "/" + pad(date.getMonth() + 1) + "/" + pad(date.getDate())
      + " " + pad(date.getHours()) + ":" + pad(date.getMinutes());
  }
  function qwUsageTypeLabel(item){
    var labels = {1: "充值", 2: "消费", 3: "管理", 4: "系统", 5: "错误", 6: "退款"};
    return (item && (item.type_label || labels[item.type])) || "其他";
  }
  function qwUsageAmount(item){
    var n = Number(item && item.points);
    if(!isFinite(n)) return "—";
    if(n < 0) return "-" + qwEsc(qwFmtCredits(Math.abs(n)));
    return qwEsc(qwFmtCredits(n));
  }
  function qwRenderUsage(r){
    var u = (r && r.usage) || null;
    var items = (u && Array.isArray(u.items)) ? u.items : [];
    var total = Number(u && u.total);
    if(!isFinite(total)) total = items.length;
    var type = Number(_qwUsage.type) || 0;
    var typeLabels = [[0, "全部"], [1, "充值"], [2, "消费"], [3, "管理"], [4, "系统"], [5, "错误"], [6, "退款"]];
    var typeOptions = typeLabels.map(function(option){
      return '<option value="' + option[0] + '"' + (option[0] === type ? " selected" : "") + '>' + option[1] + '</option>';
    }).join('');
    var rangeButtons = [["today", "今天"], ["7d", "7天"], ["30d", "30天"]].map(function(option){
      return '<button type="button" class="sec mini" onclick="QuWorkAccounts.creditsUsageRange(\'' + option[0]
        + '\')" style="' + (_qwUsage.preset === option[0] ? "font-weight:700;" : "") + '">' + option[1] + '</button>';
    }).join("");
    var pageSizes = [10, 20, 50].map(function(size){
      return '<option value="' + size + '"' + (Number(_qwUsage.page_size) === size ? " selected" : "") + '>' + size + ' 条/页</option>';
    }).join('');
    var rows = items.length ? items.map(function(item){
      return '<tr><td>' + qwEsc(qwUsageTime(item.created_at)) + '</td><td><span class="badge mini">'
        + qwEsc(qwUsageTypeLabel(item)) + '</span></td><td>' + qwEsc(item.model_name || "—")
        + '</td><td style="white-space:nowrap;text-align:right">' + qwUsageAmount(item) + '</td></tr>';
    }).join('') : '<tr><td colspan="4" style="text-align:center;color:var(--dim);padding:18px">暂无使用记录</td></tr>';
    var page = Math.max(1, Number(_qwUsage.page) || 1);
    var pages = Math.max(1, Math.ceil(total / Math.max(1, Number(_qwUsage.page_size) || 10)));
    return '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:10px 0 6px">'
      + '<span style="color:var(--dim)">类型</span>'
      + '<select id="qwUsageType" onchange="QuWorkAccounts.creditsUsageType(this.value)" style="width:auto;min-width:92px">' + typeOptions + '</select>'
      + '<span style="display:inline-flex;gap:4px">' + rangeButtons + '</span>'
      + '<input type="date" id="qwUsageStartDate" value="' + qwEsc(_qwUsage.start_date) + '" onchange="QuWorkAccounts.creditsUsageDate(\'start\',this.value)" style="width:auto">'
      + '<span style="color:var(--dim)">—</span>'
      + '<input type="date" id="qwUsageEndDate" value="' + qwEsc(_qwUsage.end_date) + '" onchange="QuWorkAccounts.creditsUsageDate(\'end\',this.value)" style="width:auto">'
      + '</div>'
      + '<div style="max-height:360px;overflow:auto"><table class="data-cards" style="width:100%">'
      + '<thead><tr><th>时间</th><th>类型</th><th>模型</th><th style="text-align:right">积分</th></tr></thead>'
      + '<tbody>' + rows + '</tbody></table></div>'
      + '<div style="display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap">'
      + '<span class="tw-help-tight">共 ' + qwEsc(total) + ' 条数据</span>'
      + '<span style="margin-left:auto"></span>'
      + '<select id="qwUsagePageSize" onchange="QuWorkAccounts.creditsUsagePageSize(this.value)" style="width:auto">' + pageSizes + '</select>'
      + '<button type="button" class="sec mini" ' + (page <= 1 ? 'disabled' : 'onclick="QuWorkAccounts.creditsUsagePage(-1)"') + '>‹</button>'
      + '<span>' + qwEsc(page) + '</span>'
      + '<button type="button" class="sec mini" ' + (page >= pages ? 'disabled' : 'onclick="QuWorkAccounts.creditsUsagePage(1)"') + '>›</button>'
      + '</div>';
  }
  function qwRenderCredits(r, errorText){
    var body = document.getElementById("quworkCreditsBody");
    if(!body) return;
    var d = (r && r.detail) || {};
    var unit = d.unit || "积分";
    var sub = d.active_subscription;
    var subText = sub == null ? "—" : (typeof sub === "object" ? (sub.name || sub.plan || JSON.stringify(sub)) : String(sub));
    var totalNum = Number(d.total);
    var remainNum = Number(r && r.credits);
    var usedText = (isFinite(totalNum) && isFinite(remainNum) && totalNum >= remainNum)
      ? qwFmtCredits(totalNum - remainNum) : "—";
    body.innerHTML = (errorText ? '<div class="tw-error-note" style="margin-bottom:10px;color:var(--bad)">本次刷新失败，以下为上次成功数据：' + qwEsc(errorText) + '</div>' : '')
      + '<table class="data-cards"><tbody>'
      + '<tr><td style="width:130px;color:var(--dim)">账号</td><td>' + qwEsc((r && (r.nickname || r.uid)) || _qwCreditsUid) + '</td></tr>'
      + '<tr><td style="color:var(--dim)">渠道</td><td>QuWork</td></tr>'
      + '<tr><td style="color:var(--dim)">剩余积分</td><td><b>' + qwCreditDetailText(r && r.credits) + '</b> ' + qwEsc(unit) + '</td></tr>'
      + '<tr><td style="color:var(--dim)">总积分</td><td>' + qwCreditDetailText(d.total) + '</td></tr>'
      + '<tr><td style="color:var(--dim)">已用积分</td><td>' + usedText + '</td></tr>'
      + '<tr><td style="color:var(--dim)">限时积分</td><td>' + qwCreditDetailText(d.limited) + '</td></tr>'
      + '<tr><td style="color:var(--dim)">永久积分</td><td>' + qwCreditDetailText(d.permanent) + '</td></tr>'
      + '<tr><td style="color:var(--dim)">即将过期</td><td>—</td></tr>'
      + '<tr><td style="color:var(--dim)">生效订阅</td><td>' + qwEsc(subText) + '</td></tr>'
      + '<tr><td style="color:var(--dim)">快照时间</td><td>' + qwEsc((r && r.credit_at) || "—") + '</td></tr>'
      + '</tbody></table>'
      + '<div class="tw-help-tight" style="margin-top:12px">使用明细</div>'
      + qwRenderUsage(r)
      + '<div class="tw-help-tight" style="margin-top:6px">使用明细实时读取自 QuWork 上游；类型、日期和分页会重新查询。</div>';
  }
  var qwLoadCreditsUsage = async function(resetPage){
    if(resetPage) _qwUsage.page = 1;
    var seq = ++_qwCreditsSeq;
    var payload = {uid: _qwCreditsUid, refresh: true, page: _qwUsage.page,
      page_size: _qwUsage.page_size, type: _qwUsage.type,
      start_timestamp: _qwUsage.start_timestamp, end_timestamp: _qwUsage.end_timestamp};
    try{
      var r = await postJSON("/quwork/accounts/credits", payload);
      if(seq !== _qwCreditsSeq) return;
      window.__QW_CREDITS_CACHE = r || {};
      window.__QW_CREDITS_CACHE_UID = _qwCreditsUid;
      _qwCreditsCacheUid = _qwCreditsUid;
      qwRenderCredits(r || {});
    }catch(e){
      if(seq !== _qwCreditsSeq) return;
      if(window.__QW_CREDITS_CACHE && _qwCreditsCacheUid === _qwCreditsUid) qwRenderCredits(window.__QW_CREDITS_CACHE, qwErr(e));
      else {
        var body2 = document.getElementById("quworkCreditsBody");
        if(body2) body2.innerHTML = '<div class="empty">读取失败：' + qwEsc(qwErr(e)) + '</div>';
      }
    }
  };
  var quworkCreditsDetail = async function(uid, refresh){
    uid = String(uid || "");
    if(uid !== _qwCreditsUid) qwUsageReset();
    _qwCreditsUid = uid;
    var mask = document.getElementById("quworkCreditsModal");
    if(!mask){
      mask = document.createElement("div");
      mask.className = "modal-mask";
      mask.id = "quworkCreditsModal";
      mask.innerHTML = '<div class="modal" role="dialog" aria-modal="true" style="width:min(760px,100%)">'
        + '<div class="modal-hd"><h2 id="quworkCreditsTitle">使用明细</h2><button type="button" class="sec mini" id="quworkCreditsRefresh" style="margin-left:auto;margin-right:8px">刷新</button><button class="modal-x" aria-label="关闭">×</button></div>'
        + '<div class="modal-bd" id="quworkCreditsBody"><div class="empty">正在读取…</div></div></div>';
      document.body.appendChild(mask);
      mask.addEventListener("click", function(ev){ if(ev.target === mask) mask.classList.remove("show"); });
      var xbtn = mask.querySelector(".modal-x");
      if(xbtn) xbtn.addEventListener("click", function(){ mask.classList.remove("show"); });
      var rbtn = mask.querySelector("#quworkCreditsRefresh");
      if(rbtn) rbtn.addEventListener("click", function(){ quworkCreditsDetail(_qwCreditsUid, true); });
    }
    mask.classList.add("show");
    var title = mask.querySelector("#quworkCreditsTitle");
    if(title) title.textContent = "使用明细";
    await qwLoadCreditsUsage(true);
  };
  var qwCreditsUsageType = function(value){
    _qwUsage.type = Number(value) || 0;
    _qwUsage.page = 1;
    qwLoadCreditsUsage();
  };
  var qwCreditsUsageRange = function(preset){
    var range = qwUsageRange(preset);
    _qwUsage.preset = range.preset;
    _qwUsage.start_date = range.start_date;
    _qwUsage.end_date = range.end_date;
    _qwUsage.start_timestamp = range.start_timestamp;
    _qwUsage.end_timestamp = range.end_timestamp;
    _qwUsage.page = 1;
    qwLoadCreditsUsage();
  };
  var qwCreditsUsageDate = function(which, value){
    value = String(value || "");
    if(!/^\d{4}-\d{2}-\d{2}$/.test(value)) return;
    var start = _qwUsage.start_date;
    var end = _qwUsage.end_date;
    if(which === "start") start = value; else end = value;
    if(start > end){ if(which === "start") end = start; else start = end; }
    var startDate = new Date(start + "T00:00:00");
    var endDate = new Date(end + "T00:00:00");
    if(isNaN(startDate.getTime()) || isNaN(endDate.getTime())) return;
    var next = new Date(endDate.getFullYear(), endDate.getMonth(), endDate.getDate() + 1);
    _qwUsage.preset = "custom";
    _qwUsage.start_date = start;
    _qwUsage.end_date = end;
    _qwUsage.start_timestamp = Math.floor(startDate.getTime() / 1000);
    _qwUsage.end_timestamp = Math.floor(next.getTime() / 1000) - 1;
    _qwUsage.page = 1;
    qwLoadCreditsUsage();
  };
  var qwCreditsUsagePageSize = function(value){
    _qwUsage.page_size = Number(value) || 10;
    _qwUsage.page = 1;
    qwLoadCreditsUsage();
  };
  var qwCreditsUsagePage = function(delta){
    _qwUsage.page = Math.max(1, (Number(_qwUsage.page) || 1) + Number(delta || 0));
    qwLoadCreditsUsage();
  };

  function toggleQuworkAdvanced(btn){
    var adv = qwId("quworkAdvancedTools");
    if(!adv) return;
    var collapsed = adv.classList.toggle("is-collapsed");
    if(btn) btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
  }
  var toggleQuworkAccountsSection = function(evt){
    if(evt && evt.preventDefault) evt.preventDefault();
    var body = qwId("quworkAccountsBody");
    var btn = qwId("quworkAccountsToggle");
    if(!body || !body.classList) return;
    var collapsed = body.classList.toggle("collapsed");
    if(btn) btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
  };
  var quworkToggleImportBox = function(btn){
    var box = qwId("quworkImportBox");
    if(!box) return;
    var willShow = !!box.hidden;
    box.hidden = !willShow;
    if(btn) btn.setAttribute("aria-expanded", willShow ? "true" : "false");
  };

  var quworkImport = async function(btn){
    var ta = qwId("quworkImportInput");
    var text = ta ? ta.value.trim() : "";
    if(!text){ qwMsg("请先粘贴网页版登录态 JSON"); return; }
    if(btn) btn.disabled = true;
    try{
      var r = await postJSON("/quwork/accounts/import", {input: text});
      if(r && r.ok){ qwMsg(""); if(ta) ta.value = ""; qwToast("QuWork 导入成功", "ok"); await loadQuworkOverview(true); }
      else { var errText = (r && r.errors && r.errors[0] && (r.errors[0].error || r.errors[0])) || "QuWork 导入失败"; qwMsg(errText); qwSummary("QuWork 导入失败：" + errText, "bad"); qwToast("QuWork 导入失败：" + errText, "bad"); }
    }catch(e){ qwMsg(qwErr(e)); qwSummary("QuWork 导入失败：" + qwErr(e), "bad"); qwToast("QuWork 导入失败：" + qwErr(e), "bad"); }
    finally{ if(btn) btn.disabled = false; }
  };
  var saveQuworkSettings = async function(btn){
    if(btn) btn.disabled = true;
    try{
      var payload = {
        enabled: !!(qwId("setQuworkEnabled") || {}).checked,
        credits_auto_claim: !!(qwId("setQuworkAutoClaim") || {}).checked,
        max_concurrent: Math.max(1, Math.min(50, Number((qwId("setQuworkMaxConcurrent") || {}).value) || 2)),
        timeout_seconds: Number((qwId("setQuworkTimeout") || {}).value || 30),
        stream_timeout_seconds: Number((qwId("setQuworkStreamTimeout") || {}).value || 600),
        busy_wait_seconds: Number((qwId("setQuworkBusyWait") || {}).value || 0),
        model_unusable_ttl_seconds: Number((qwId("setQuworkModelUnusableTTL") || {}).value || 0),
        soft_cooldown_seconds: Number((qwId("setQuworkSoftCooldown") || {}).value || 0),
        err_cooldown_seconds: Number((qwId("setQuworkErrCooldown") || {}).value || 0),
        err_threshold: Number((qwId("setQuworkErrThreshold") || {}).value || 3),
        credits_auto_refresh: !!(qwId("setQuworkAutoRefresh") || {}).checked,
        refresh_skew_seconds: Number((qwId("setQuworkRefreshSkew") || {}).value || 3600),
        hourly_limit: Number((qwId("setQuworkHourlyLimit") || {}).value || 0)
      };
      var r = await postJSON("/settings/save", {quwork: payload});
      if(r && r.quwork) qwFillSettings(r.quwork);
      qwHint("QuWork 设置已保存", true);
      await loadQuworkOverview(true);
    }catch(e){ qwHint("QuWork 连接失败: " + qwErr(e), false); }
    finally{ if(btn) btn.disabled = false; }
  };
  var testQuworkConnection = async function(btn){
    if(btn) btn.disabled = true;
    try{ var r = await postJSON("/quwork/test", {}); qwHint("QuWork 连接正常 · " + ((r && r.accounts) || 0) + " 个账号", true); }
    catch(e){ qwHint("QuWork 连接失败: " + qwErr(e), false); }
    finally{ if(btn) btn.disabled = false; }
  };

  var qwLoginWx = {sid: "", gen: 0, active: false};
  var qwLoginBindSid = "";
  var qwLoginCodeTimer = null;
  var qwLoginCurrentTab = "phone";

  function qwLoginHintSet(text, kind){
    var e = qwId("quworkLoginHint"); if(!e) return;
    e.textContent = text || "";
    e.style.color = kind === "ok" ? "var(--good)" : (kind === "error" ? "var(--bad)" : "var(--dim)");
  }
  function qwWechatHintSet(text, kind){
    var e = qwId("quworkLoginWechatHint"); if(!e) return;
    e.textContent = text || "";
    e.style.color = kind === "ok" ? "var(--good)" : (kind === "error" ? "var(--bad)" : "var(--dim)");
  }
  function qwLoginShowTab(tab){
    qwLoginCurrentTab = tab === "wechat" ? "wechat" : "phone";
    var phoneBox = qwId("quworkLoginPhoneBox");
    var wxBox = qwId("quworkLoginWechatBox");
    if(phoneBox) phoneBox.style.display = qwLoginCurrentTab === "wechat" ? "none" : "";
    if(wxBox) wxBox.style.display = qwLoginCurrentTab === "wechat" ? "" : "none";
    var pbtn = qwId("quworkLoginTabPhone"), wbtn = qwId("quworkLoginTabWechat");
    if(pbtn) pbtn.style.fontWeight = qwLoginCurrentTab === "phone" ? "700" : "500";
    if(wbtn) wbtn.style.fontWeight = qwLoginCurrentTab === "wechat" ? "700" : "500";
  }
  function qwLoginBindHint(text){
    var e = qwId("quworkLoginBindHint"); if(!e) return;
    e.textContent = text || "";
    e.style.display = text ? "" : "none";
  }
  function qwStopWechat(cancel){
    qwLoginWx.gen += 1;
    qwLoginWx.active = false;
    var sid = qwLoginWx.sid;
    qwLoginWx.sid = "";
    if(cancel && sid) postJSON("/quwork/accounts/login/wechat/cancel", {session_id: sid}).catch(function(){});
  }
  var quworkOpenLogin = function(tab){
    if(qwLoginWx.active) qwStopWechat(true);
    qwLoginBindSid = "";
    qwLoginBindHint("");
    qwLoginHintSet("");
    var modal = qwId("quworkLoginModal"); if(modal) modal.classList.add("show");
    var chosen = tab === "wechat" ? "wechat" : "phone";
    qwLoginShowTab(chosen);
    if(chosen === "wechat") quworkStartWechat();
    else { var inp = qwId("quworkLoginPhoneInput"); if(inp && inp.focus) try{ inp.focus(); }catch(e){} }
  };
  var quworkLoginTab = function(tab){
    if(tab !== "wechat" && qwLoginWx.active) qwStopWechat(true);
    qwLoginShowTab(tab);
    if(tab === "wechat" && !qwLoginWx.active) quworkStartWechat();
  };
  var quworkCloseLogin = function(){
    qwStopWechat(true);
    var modal = qwId("quworkLoginModal"); if(modal) modal.classList.remove("show");
  };
  function qwStartCodeCooldown(seconds){
    var btn = qwId("quworkLoginSendCodeBtn"); if(!btn) return;
    if(qwLoginCodeTimer){ clearInterval(qwLoginCodeTimer); qwLoginCodeTimer = null; }
    var left = Math.max(1, Number(seconds) || 60);
    function tick(){
      if(left > 0){
        btn.disabled = true;
        btn.textContent = "重新发送 (" + left + ")";
        left -= 1;
      } else {
        if(qwLoginCodeTimer){ clearInterval(qwLoginCodeTimer); qwLoginCodeTimer = null; }
        btn.disabled = false;
        btn.textContent = "获取验证码";
      }
    }
    tick();
    qwLoginCodeTimer = setInterval(tick, 1000);
  }
  var quworkSendCode = async function(btn){
    var inp = qwId("quworkLoginPhoneInput");
    var phone = inp ? inp.value.trim() : "";
    if(!/^1[3-9]\d{9}$/.test(phone)){ qwLoginHintSet("请输入正确的 11 位手机号", "error"); return; }
    if(qwLoginCodeTimer) return;
    if(btn) btn.disabled = true;
    qwLoginHintSet("正在发送验证码…", "");
    try{
      var r = await postJSON("/quwork/accounts/login/sms/send", {phone: phone});
      qwLoginHintSet(r && r.message ? r.message : "验证码已发送，请查收短信", "ok");
      qwStartCodeCooldown(r && r.cooldown ? r.cooldown : 60);
    }catch(e){ qwLoginHintSet(qwErr(e), "error"); if(btn && !qwLoginCodeTimer) btn.disabled = false; }
  };
  var quworkPhoneLogin = async function(btn){
    var pin = qwId("quworkLoginPhoneInput"), cin = qwId("quworkLoginCodeInput");
    var phone = pin ? pin.value.trim() : "", code = cin ? cin.value.trim() : "";
    if(!/^1[3-9]\d{9}$/.test(phone)){ qwLoginHintSet("请输入正确的 11 位手机号", "error"); return; }
    if(!/^\d{4,8}$/.test(code)){ qwLoginHintSet("请输入正确的短信验证码", "error"); return; }
    if(btn) btn.disabled = true;
    qwLoginHintSet("正在登录…", "");
    try{
      var payload = {phone: phone, verification_code: code};
      if(qwLoginBindSid) payload.wechat_session_id = qwLoginBindSid;
      var r = await postJSON("/quwork/accounts/login/sms", payload);
      qwLoginHintSet((r && r.message) || "登录成功，已加入账号池", "ok");
      toast("QuWork 手机号登录成功");
      qwLoginBindSid = "";
      qwLoginBindHint("");
      if(qwLoginWx.sid){ qwLoginWx.sid = ""; qwLoginWx.active = false; }
      await loadQuworkOverview(true);
      setTimeout(function(){ quworkCloseLogin(); }, 800);
    }catch(e){ qwLoginHintSet(qwErr(e), "error"); }
    finally{ if(btn) btn.disabled = false; }
  };
  async function qwPollWechat(gen){
    if(gen !== qwLoginWx.gen || !qwLoginWx.active || !qwLoginWx.sid) return;
    var r;
    try{
      r = await postJSON("/quwork/accounts/login/wechat/poll", {session_id: qwLoginWx.sid});
    }catch(e){
      if(gen === qwLoginWx.gen){
        qwLoginWx.active = false;
        qwWechatHintSet("微信扫码登录失败：" + qwErr(e), "error");
      }
      return;
    }
    if(gen !== qwLoginWx.gen) return;
    var bad = r && (r.status === "error" || r.status === "expired");
    qwWechatHintSet((r && r.message) || "等待扫码…", bad ? "error" : "");
    if(r && r.status === "success"){
      qwLoginWx.active = false;
      qwLoginWx.sid = "";
      toast("QuWork 微信登录成功");
      await loadQuworkOverview(true);
      quworkCloseLogin();
      return;
    }
    if(r && r.status === "need_bind"){
      qwLoginWx.active = false;
      qwLoginBindSid = qwLoginWx.sid;
      qwLoginBindHint("该微信尚未绑定 QuWork 账号，请输入手机号和验证码完成登录，登录后会自动绑定微信。");
      qwLoginShowTab("phone");
      var pin = qwId("quworkLoginPhoneInput"); if(pin && pin.focus) try{ pin.focus(); }catch(e){}
      return;
    }
    if(r && (r.status === "pending" || r.status === "scanned")){
      setTimeout(function(){ qwPollWechat(gen); }, 300);
      return;
    }
    qwLoginWx.active = false;
  }
  var quworkStartWechat = async function(btn){
    if(btn) btn.disabled = true;
    var oldSid = qwLoginWx.sid;
    qwLoginWx.gen += 1;
    var gen = qwLoginWx.gen;
    qwLoginWx.active = false;
    qwLoginWx.sid = "";
    if(oldSid) postJSON("/quwork/accounts/login/wechat/cancel", {session_id: oldSid}).catch(function(){});
    var img = qwId("quworkLoginQr");
    if(img){ img.removeAttribute("src"); img.style.display = "none"; }
    qwWechatHintSet("正在生成微信二维码…", "");
    try{
      var r = await postJSON("/quwork/accounts/login/wechat/start", {});
      if(gen !== qwLoginWx.gen) return;
      if(!r || !r.session_id || !r.qr_image_url) throw new Error("没有返回微信二维码");
      qwLoginWx.sid = r.session_id;
      qwLoginWx.active = true;
      if(img){ img.src = r.qr_image_url; img.style.display = ""; }
      qwWechatHintSet(r.message || "请用微信扫一扫，并在手机上确认登录", "");
      setTimeout(function(){ qwPollWechat(gen); }, 0);
    }catch(e){
      qwLoginWx.active = false;
      qwWechatHintSet("生成微信二维码失败：" + qwErr(e), "error");
    }finally{ if(btn) btn.disabled = false; }
  };
  function ensureLoaded(force){
    if(!force && QW_OVERVIEW) return Promise.resolve(QW_OVERVIEW);
    return loadQuworkOverview(true);
  }
  function quworkAccountsList(){
    return (QW_OVERVIEW && Array.isArray(QW_OVERVIEW.accounts)) ? QW_OVERVIEW.accounts : [];
  }
  /* 账号健康口径：概览卡、pulse 健康图、控制台健康条共用同一判断。 */
  function quworkHealthy(a){
    if(!a) return false;
    if(a.disabled || a.needs_relogin || a.cooling || a.reserve_hit || a.credit_exhausted
       || a.daily_limit_blocked || a.credit_limit_reached
       || (a.blocked_models && a.blocked_models.length)) return false;
    return !String(a.last_error || a.reason || "").trim();
  }
  function quworkSetFilters(patch){
    if(patch && typeof patch === "object"){
      ["query", "status", "group"].forEach(function(k){
        if(Object.prototype.hasOwnProperty.call(patch, k)) QW_FILTERS[k] = String(patch[k] == null ? "" : patch[k]);
      });
    }
    return QW_FILTERS;
  }
  /* 跨区唯一入口：状态只经 overview()/accounts()/ensureLoaded() 等窄方法读取；
     UI 动作全挂在本对象上，不再向 window 散落 quworkXxx 全局函数与 QUWORK_* 状态。 */
  window.QuWorkAccounts = {
    overview: function(){ return QW_OVERVIEW; },
    accounts: quworkAccountsList,
    usageByAccount: function(){ return QW_USAGE_BY_ACCOUNT; },
    usageToday: function(){ return QW_USAGE_TODAY; },
    filters: function(){ return QW_FILTERS; },
    setFilters: quworkSetFilters,
    isLoaded: function(){ return !!QW_OVERVIEW; },
    ensureLoaded: ensureLoaded,
    refresh: function(){ return loadQuworkOverview(true); },
    load: loadQuworkOverview,
    healthy: quworkHealthy,
    stateLabel: quworkStateLabel,
    accountStateKey: quworkAccountStateKey,
    checkinLabel: quworkCheckinLabel,
    matchesFilters: qwAccountMatchesFilters,
    filteredAccounts: quworkFilteredAccounts,
    visibleAccounts: quworkVisibleAccounts,
    selectionUids: quworkSelUids,
    clearSelection: quworkClearSelection,
    scopeUids: quworkScopeUids,
    toggleSelection: toggleQuworkSelection,
    toggleSelAll: toggleQuworkSelAll,
    filterChange: quworkFilterChange,
    clearFilters: clearQuworkFilters,
    toggleGroupView: toggleQuworkGroupView,
    toggleGroupCollapse: toggleQuworkGroupCollapse,
    focusGroup: quworkFocusGroup,
    changePage: quworkChangePage,
    gotoPage: quworkGotoPage,
    rowHtml: quworkAccountRowHtml,
    render: renderQuworkAccounts,
    reportResults: qwReport,
    probeAll: quworkProbeAll,
    checkinAll: quworkCheckinAll,
    refreshCredits: refreshQuworkCredits,
    testAll: quworkTestAll,
    keepalive: quworkKeepalive,
    clearCooldownAll: quworkClearCooldownAll,
    setAll: quworkSetAll,
    deleteSelected: quworkDeleteSelected,
    setGroupEnabled: quworkSetGroupEnabled,
    accountAction: quworkAccountAction,
    setProxy: quworkSetProxy,
    setWeight: quworkSetWeight,
    setReserve: quworkSetReserve,
    editGroup: quworkEditGroup,
    editNote: quworkEditNote,
    editDisabledModels: quworkEditDisabledModels,
    creditsDetail: quworkCreditsDetail,
    creditsUsageType: qwCreditsUsageType,
    creditsUsageRange: qwCreditsUsageRange,
    creditsUsageDate: qwCreditsUsageDate,
    creditsUsagePageSize: qwCreditsUsagePageSize,
    creditsUsagePage: qwCreditsUsagePage,
    toggleAdvanced: toggleQuworkAdvanced,
    toggleSection: toggleQuworkAccountsSection,
    toggleImportBox: quworkToggleImportBox,
    importAccount: quworkImport,
    saveSettings: saveQuworkSettings,
    testConnection: testQuworkConnection,
    openLogin: quworkOpenLogin,
    loginTab: quworkLoginTab,
    closeLogin: quworkCloseLogin,
    sendCode: quworkSendCode,
    phoneLogin: quworkPhoneLogin,
    startWechat: quworkStartWechat
  };
  function qwInit(){
    qwBindAccounts();
    loadQuworkSettingsState();
    if(window.VIEW_REALM === "quwork") loadQuworkOverview(true);
  }
  if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", qwInit);
  else qwInit();
})();
