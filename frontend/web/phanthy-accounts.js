/* Phanthy 第六出口的主面板账号区。
 *
 * 这里只做薄接线：账号列表来自 /phanthy/overview，金额是 points，登录仍走
 * OAuth PKCE + 完整回跳网址，或粘贴含 refresh_token 的凭据 JSON。真正的
 * 三协议、目录、签到与账本在 backend/wb_phanthy.py，本文件不复制业务逻辑。
 */
(function(){
  "use strict";

  var state = {loaded: false, overview: null, login: null, busy: false};
  var filters = {query: "", status: "all"};
  var selected = new Set();
  var loadInFlight = null;
  var colVisible = {group: true, note: true, error: true};
  try {
    var savedCols = JSON.parse(window.localStorage.getItem("wb.phanthy.cols") || "null");
    if(savedCols && typeof savedCols === "object"){
      ["group", "note", "error"].forEach(function(k){
        if(typeof savedCols[k] === "boolean") colVisible[k] = savedCols[k];
      });
    }
  } catch(e) {}

  function paId(id){ return document.getElementById(id); }
  function paEsc(v){
    return String(v == null ? "" : v).replace(/[&<>"']/g, function(c){
      return ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"})[c];
    });
  }
  function paErr(e){ return (e && (e.message || e.detail || e.error)) || String(e || "未知错误"); }
  function paToast(msg, kind){
    if(msg && typeof window.toast === "function"){
      try { window.toast(msg, kind || "ok"); } catch(e) {}
    }
  }
  function paPanelToken(){
    try { return window.PANEL_TOKEN || sessionStorage.getItem("wb-panel-token") || ""; }
    catch(e) { return window.PANEL_TOKEN || ""; }
  }
  function paGet(url){
    if(typeof window.getJSON === "function") return window.getJSON(url);
    return fetch(url, {headers: {"X-Panel-Token": paPanelToken()}}).then(function(r){
      if(!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }
  function paPost(url, body){
    if(typeof window.postJSON === "function") return window.postJSON(url, body || {});
    return fetch(url, {method: "POST", headers: {"Content-Type": "application/json",
      "X-Panel-Token": paPanelToken()}, body: JSON.stringify(body || {})}).then(function(r){
      if(!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }
  function paNote(msg, kind){
    var e = paId("phanthyNote");
    if(e){
      e.textContent = msg || "";
      e.className = "pagesub " + (kind === "bad" ? "ph-bad" : (kind === "warn" ? "ph-warn" : "ph-ok"));
    }
    if(msg) paToast(msg, kind || "ok");
  }
  function paSettingsHint(msg, kind){
    var e = paId("setPhanthyHint");
    if(e) e.textContent = msg || "";
  }
  function paSummary(text, ok){
    var e = paId("phanthyActionSummary");
    if(!e) return;
    e.hidden = !text;
    e.textContent = text || "";
    e.className = "phanthy-action-summary" + (text ? (ok ? " ok" : " bad") : "");
  }

  function accounts(){
    return state.overview && Array.isArray(state.overview.accounts)
      ? state.overview.accounts : [];
  }
  function healthy(a){
    return !!(a && !a.disabled && a.healthy === true);
  }
  function accountState(a){
    if(!a) return "error";
    if(a.disabled) return "disabled";
    if(a.cooldown_until && Number(a.cooldown_until) > Date.now() / 1000) return "cooling";
    if(a.healthy === false || String(a.last_error || "").trim()) return "error";
    return "healthy";
  }
  function filteredAccounts(){
    var q = String(filters.query || "").trim().toLowerCase();
    return accounts().filter(function(a){
      if(q){
        var hay = [a.uid, a.name, a.email, a.note, a.group].join(" ").toLowerCase();
        if(hay.indexOf(q) < 0) return false;
      }
      if(filters.status !== "all" && accountState(a) !== filters.status) return false;
      return true;
    });
  }
  function selectionUids(){
    var ids = [];
    accounts().forEach(function(a){
      if(selected.has(String(a.uid))) ids.push(String(a.uid));
    });
    return ids;
  }
  function scopeUids(enabledOnly){
    var ids = selectionUids();
    if(ids.length) return ids;
    return filteredAccounts().filter(function(a){
      return !enabledOnly || !a.disabled;
    }).map(function(a){ return String(a.uid); });
  }
  function paFmtPoints(v){
    if(v == null || v === "") return "—";
    var n = Number(v);
    if(!isFinite(n)) return String(v);
    try { return n.toLocaleString("zh-CN", {maximumFractionDigits: 2}); }
    catch(e) { return String(n); }
  }
  function paCheckinText(c){
    if(!c || typeof c !== "object") return "未签到";
    var st = String(c.status || "");
    var label = st === "claimed" ? "今日已签" : (st === "done" ? "今日已签"
      : (st === "pending" ? "待签到" : "未签到"));
    var credit = Number(c.credit || 0);
    if(credit > 0) label += " +" + credit;
    return label;
  }
  function paCheckinTitle(c){
    if(!c || typeof c !== "object") return "还没有签到记录";
    return "日：" + (c.day || "—") + " · 状态：" + (c.status || "—")
      + (c.credit != null ? " · 到账：" + c.credit : "");
  }

  function paSyncCols(){
    var nodes = document.querySelectorAll ? document.querySelectorAll("[data-phanthy-col]") : [];
    for(var i = 0; i < nodes.length; i++){
      var k = nodes[i].getAttribute("data-phanthy-col");
      if(k && Object.prototype.hasOwnProperty.call(colVisible, k)) nodes[i].checked = !!colVisible[k];
    }
  }
  function paColClasses(){
    var cls = "data-cards account-cards phanthy-table";
    if(!colVisible.group) cls += " phanthy-hide-group";
    if(!colVisible.note) cls += " phanthy-hide-note";
    if(!colVisible.error) cls += " phanthy-hide-error";
    return cls;
  }
  function paRowHtml(a){
    var uid = String(a.uid || "");
    var st = accountState(a);
    var labels = {healthy: "可用", cooling: "冷却中", error: "有错误", disabled: "已停用"};
    var tones = {healthy: "ok", cooling: "warn", error: "bad", disabled: "off"};
    var name = a.name || a.email || uid;
    var showEmail = a.email && a.email !== name;
    var err = String(a.last_error || "").trim();
    var action = st === "disabled" ? "enable" : "disable";
    var checkin = paCheckinText(a.checkin);
    var tip = "昵称、备注、分组或 UID";
    return '<tr data-phanthy-uid="' + paEsc(uid) + '">'
      + '<td class="acct-check" style="text-align:center"><input type="checkbox" class="phanthy-select" data-uid="' + paEsc(uid) + '"'
      + (selected.has(uid) ? " checked" : "") + ' onchange="PhanthyAccounts.toggleSelection(this)" aria-label="选择这个账号"></td>'
      + '<td><div class="phanthy-acct-name"><b>' + paEsc(name) + '</b></div>'
      + '<div class="phanthy-uid mono" title="' + paEsc(uid) + '">' + paEsc(uid.slice(0, 12)) + '</div>'
      + (showEmail ? '<div class="phanthy-sub">' + paEsc(a.email) + '</div>' : '') + '</td>'
      + '<td class="pa-col-group">' + paEsc(a.group || "—") + '</td>'
      + '<td><span class="badge ' + (tones[st] || "off") + ' mini">' + (labels[st] || paEsc(st)) + '</span></td>'
      + '<td class="phanthy-credits">' + paEsc(paFmtPoints(a.credits)) + ' <span class="phanthy-sub">points</span></td>'
      + '<td><span class="badge ' + (a.checkin && a.checkin.status === "claimed" ? "ok" : "s") + ' mini" title="' + paEsc(paCheckinTitle(a.checkin)) + '">' + paEsc(checkin) + '</span></td>'
      + '<td class="pa-col-note">' + paEsc(a.note || "—") + '</td>'
      + '<td class="pa-col-error phanthy-err" title="' + paEsc(err) + '">' + paEsc(err || "—") + '</td>'
      + '<td><div class="phanthy-actions">'
      + '<button type="button" class="sec mini" data-pa-action="test" data-uid="' + paEsc(uid) + '" onclick="PhanthyAccounts.accountAction(this.getAttribute(\'data-pa-action\'),this.getAttribute(\'data-uid\'))">测试</button>'
      + '<button type="button" class="sec mini" data-pa-action="' + action + '" data-uid="' + paEsc(uid) + '" onclick="PhanthyAccounts.accountAction(this.getAttribute(\'data-pa-action\'),this.getAttribute(\'data-uid\'))">' + (st === "disabled" ? "启用" : "停用") + '</button>'
      + '<button type="button" class="sec mini" data-pa-action="checkin" data-uid="' + paEsc(uid) + '" onclick="PhanthyAccounts.accountAction(this.getAttribute(\'data-pa-action\'),this.getAttribute(\'data-uid\'))">签到</button>'
      + '<button type="button" class="sec mini" data-pa-action="credits" data-uid="' + paEsc(uid) + '" onclick="PhanthyAccounts.accountAction(this.getAttribute(\'data-pa-action\'),this.getAttribute(\'data-uid\'))">刷新余额</button>'
      + (st === "cooling" ? '<button type="button" class="sec mini" data-pa-action="clear-cooldown" data-uid="' + paEsc(uid) + '" onclick="PhanthyAccounts.accountAction(this.getAttribute(\'data-pa-action\'),this.getAttribute(\'data-uid\'))">清冷却</button>' : '')
      + '<button type="button" class="sec mini danger" data-pa-action="delete" data-uid="' + paEsc(uid) + '" onclick="PhanthyAccounts.accountAction(this.getAttribute(\'data-pa-action\'),this.getAttribute(\'data-uid\'))">删除</button>'
      + '</div></td></tr>';
  }
  function updateSelectionUI(){
    var host = paId("phanthyAccounts");
    if(host && typeof host.querySelectorAll === "function"){
      var boxes = host.querySelectorAll(".phanthy-select");
      for(var i = 0; i < boxes.length; i++){
        boxes[i].checked = selected.has(String(boxes[i].getAttribute("data-uid")));
      }
    }
    var list = filteredAccounts();
    var chosen = list.filter(function(a){ return selected.has(String(a.uid)); }).length;
    var all = paId("phanthySelAll");
    if(all){
      all.checked = list.length > 0 && chosen === list.length;
      all.indeterminate = chosen > 0 && chosen < list.length;
    }
    var fc = paId("phanthyFilterCount");
    if(fc && state.loaded){
      fc.textContent = "显示 " + list.length + " / " + accounts().length + " 个账号"
        + (selected.size ? " · 已选 " + selected.size : "");
    }
  }
  function render(){
    var host = paId("phanthyAccounts");
    var all = accounts();
    var list = filteredAccounts();
    var count = paId("phanthyAcctCount");
    if(count) count.textContent = all.length
      ? "（共 " + all.length + " 个，启用 " + all.filter(function(a){ return !a.disabled; }).length + " 个）" : "";
    var fc = paId("phanthyFilterCount");
    if(fc) fc.textContent = "显示 " + list.length + " / " + all.length + " 个账号"
      + (selected.size ? " · 已选 " + selected.size : "");
    if(!host) return;
    if(!all.length){
      host.innerHTML = '<div style="padding:24px;text-align:center;color:var(--dim)">暂无 Phanthy 账号。请用 OAuth 授权，或粘贴含 refresh_token 的凭据 JSON。</div>';
      updateSelectionUI();
      return;
    }
    if(!list.length){
      host.innerHTML = '<div class="console-filter-empty"><span>没有符合当前条件的账号</span><button type="button" class="sec mini" onclick="PhanthyAccounts.clearFilters()">清除筛选</button></div>';
      updateSelectionUI();
      return;
    }
    var head = '<div class="table-wrap"><table id="phanthyAccountsTable" class="' + paColClasses() + '"><colgroup>'
      + '<col class="pa-col-check"><col class="pa-col-account"><col class="pa-col-group"><col class="pa-col-status"><col class="pa-col-credits"><col class="pa-col-checkin"><col class="pa-col-note"><col class="pa-col-error"><col class="pa-col-actions">'
      + '</colgroup><thead><tr>'
      + '<th style="text-align:center"><input type="checkbox" id="phanthySelAll" onchange="PhanthyAccounts.toggleSelAll(this)" title="全选 / 取消全选当前列表"></th>'
      + '<th>账号</th><th class="pa-col-group">分组</th><th>状态</th><th>余额</th><th>签到</th>'
      + '<th class="pa-col-note">备注</th><th class="pa-col-error">最近错误</th><th>操作</th></tr></thead><tbody>';
    host.innerHTML = head + list.map(paRowHtml).join("") + '</tbody></table></div>';
    updateSelectionUI();
  }
  function toggleSelection(box){
    if(!box) return;
    var uid = String(box.getAttribute("data-uid") || "");
    if(box.checked) selected.add(uid); else selected.delete(uid);
    updateSelectionUI();
  }
  function toggleSelAll(box){
    var list = filteredAccounts();
    if(box && box.checked){
      list.forEach(function(a){ selected.add(String(a.uid)); });
    } else {
      list.forEach(function(a){ selected.delete(String(a.uid)); });
    }
    updateSelectionUI();
  }

  async function pullOverview(force){
    if(!force && state.loaded && state.overview) return state.overview;
    if(loadInFlight) return loadInFlight;
    state.busy = true;
    loadInFlight = (async function(){
      try {
        var r = await paGet("/phanthy/overview");
        state.overview = (r && typeof r === "object") ? r : {};
        state.loaded = true;
        render();
        return state.overview;
      } catch(e) {
        paNote("读取 Phanthy 账号失败: " + paErr(e), "bad");
        return null;
      } finally {
        state.busy = false;
        loadInFlight = null;
      }
    })();
    return loadInFlight;
  }
  function ensureLoaded(force){
    return pullOverview(!!force);
  }
  function refresh(){ return pullOverview(true); }

  function fillSettings(ph){
    ph = (ph && typeof ph === "object") ? ph : {};
    var enabled = paId("setPhanthyEnabled");
    if(enabled) enabled.checked = ph.enabled === true;
    var claim = paId("setPhanthyAutoClaim");
    if(claim) claim.checked = ph.credits_auto_claim !== false;
    var refreshCredits = paId("setPhanthyAutoRefresh");
    if(refreshCredits) refreshCredits.checked = ph.credits_auto_refresh !== false;
    var max = paId("setPhanthyMaxConcurrent");
    if(max && ph.max_concurrent != null) max.value = ph.max_concurrent;
    var timeout = paId("setPhanthyTimeout");
    if(timeout && ph.timeout_seconds != null) timeout.value = ph.timeout_seconds;
    var stream = paId("setPhanthyStreamTimeout");
    if(stream && ph.stream_timeout_seconds != null) stream.value = ph.stream_timeout_seconds;
    var st = paId("setPhanthyState");
    if(st){
      st.textContent = ph.enabled === true ? "（已启用）" : "（默认关闭）";
      st.style.color = ph.enabled === true ? "var(--accent2)" : "var(--dim)";
    }
    state.settings = ph;
  }
  async function loadSettingsState(){
    try {
      var data = await paGet("/settings");
      fillSettings(data && data.phanthy);
      return data && data.phanthy;
    } catch(e) { return null; }
  }
  function _num(id, fallback, lo, hi){
    var node = paId(id);
    var n = Number(node && node.value);
    if(!isFinite(n)) n = fallback;
    n = Math.round(n);
    return Math.max(lo, Math.min(hi, n));
  }
  async function saveSettings(btn){
    if(btn) btn.disabled = true;
    var payload = {
      enabled: !!(paId("setPhanthyEnabled") || {}).checked,
      credits_auto_claim: !!(paId("setPhanthyAutoClaim") || {}).checked,
      credits_auto_refresh: !!(paId("setPhanthyAutoRefresh") || {}).checked,
      max_concurrent: _num("setPhanthyMaxConcurrent", 2, 1, 50),
      timeout_seconds: _num("setPhanthyTimeout", 30, 1, 600),
      stream_timeout_seconds: _num("setPhanthyStreamTimeout", 600, 1, 3600)
    };
    try {
      await paPost("/settings/save", {phanthy: payload});
      paSettingsHint(payload.enabled ? "Phanthy 出口已启用" : "Phanthy 出口已停用", "ok");
      if(typeof window.refreshActiveRealm === "function") await window.refreshActiveRealm();
      if(typeof window.updateUI === "function") window.updateUI();
      if(typeof window.nextSyncChrome === "function") window.nextSyncChrome();
      await loadSettingsState();
      if(payload.enabled) await refresh();
      else if(state.loaded) render();
      paToast("Phanthy 设置已保存", "ok");
      return true;
    } catch(e) {
      paSettingsHint("保存失败: " + paErr(e), "bad");
      paToast("Phanthy 设置保存失败: " + paErr(e), "bad");
      return false;
    } finally {
      if(btn) btn.disabled = false;
    }
  }
  async function testConnection(btn){
    if(btn) btn.disabled = true;
    try {
      var r = await paPost("/phanthy/test", {});
      paSettingsHint(r && r.ok ? "Phanthy 连接正常（" + (r.accounts || 0) + " 个账号）" : "Phanthy 尚未启用或没有账号", "ok");
    } catch(e) {
      paSettingsHint("Phanthy 连接失败: " + paErr(e), "bad");
    } finally { if(btn) btn.disabled = false; }
  }
  async function loadSettingsOnce(){
    await loadSettingsState();
  }

  function showOAuth(btn){
    var box = paId("phanthyOAuthBox");
    if(box) box.hidden = false;
    return startOAuth(btn);
  }
  async function startOAuth(btn){
    if(btn) btn.disabled = true;
    try {
      var r = await paPost("/phanthy/oauth/start", {});
      if(!r || !r.url) throw new Error("未返回授权链接");
      state.login = r;
      var a = paId("phanthyOAuthLink");
      if(a){ a.href = r.url; a.hidden = false; }
      var box = paId("phanthyOAuthBox");
      if(box) box.hidden = false;
      paNote("已生成授权链接：打开授权页，完成后把地址栏完整网址粘贴到下方。", "ok");
      return r;
    } catch(e) {
      paNote("生成授权链接失败: " + paErr(e), "bad");
      return null;
    } finally { if(btn) btn.disabled = false; }
  }
  async function completeOAuth(btn){
    if(!state.login || !state.login.login_id){
      paNote("请先生成授权链接", "warn");
      return null;
    }
    var cb = String((paId("phanthyOAuthCallback") || {}).value || "").trim();
    if(!cb){ paNote("请粘贴授权后的完整回跳网址", "warn"); return null; }
    if(btn) btn.disabled = true;
    try {
      var r = await paPost("/phanthy/oauth/complete", {login_id: state.login.login_id, callback: cb});
      state.login = null;
      var inp = paId("phanthyOAuthCallback");
      if(inp) inp.value = "";
      paNote("登录成功: " + (r && (r.account || r.uid) || ""), "ok");
      await refresh();
      return r;
    } catch(e) {
      paNote("完成登录失败: " + paErr(e), "bad");
      return null;
    } finally { if(btn) btn.disabled = false; }
  }
  function toggleImportBox(btn){
    var box = paId("phanthyImportBox");
    if(!box) return;
    box.hidden = !box.hidden;
    if(btn) btn.setAttribute("aria-expanded", box.hidden ? "false" : "true");
  }
  async function importJson(btn){
    var raw = String((paId("phanthyImportJson") || {}).value || "").trim();
    if(!raw){ paNote("请粘贴凭据 JSON", "warn"); return; }
    var obj;
    try { obj = JSON.parse(raw); }
    catch(e) { paNote("凭据 JSON 解析失败", "bad"); return; }
    if(!obj || typeof obj !== "object" || Array.isArray(obj)){ paNote("需要单个凭据 JSON 对象", "warn"); return; }
    if(btn) btn.disabled = true;
    try {
      await paPost("/phanthy/accounts/import", obj);
      var inp = paId("phanthyImportJson");
      if(inp) inp.value = "";
      paNote("Phanthy 账号已导入", "ok");
      await refresh();
    } catch(e) { paNote("导入失败: " + paErr(e), "bad"); }
    finally { if(btn) btn.disabled = false; }
  }

  function reportBatch(label, uids, results){
    results = Array.isArray(results) ? results : [];
    var failed = results.filter(function(r){ return !r || r.ok === false; });
    var text = label + "：成功 " + (results.length - failed.length) + "/" + uids.length;
    if(failed.length){
      text += "；失败 " + failed.map(function(r){
        return String(r && r.uid || "?") + (r && r.error ? "（" + String(r.error).slice(0, 120) + "）" : "");
      }).join("、");
    }
    paSummary(text, failed.length === 0);
    paToast(text, failed.length ? "warn" : "ok");
  }
  function requireUids(ids, emptyText){
    if(ids.length) return true;
    paSummary(emptyText || "没有可操作的账号", false);
    paToast(emptyText || "没有可操作的账号", "warn");
    return false;
  }
  async function checkinAll(btn){
    var uids = scopeUids(true);
    if(!requireUids(uids, "没有可签到的已启用账号")) return;
    if(btn) btn.disabled = true;
    try {
      var r = await paPost("/phanthy/accounts/checkin", {uids: uids});
      reportBatch("签到", uids, (r && r.results) || []);
      await refresh();
    } catch(e) { paSummary("签到失败: " + paErr(e), false); paToast("签到失败: " + paErr(e), "bad"); }
    finally { if(btn) btn.disabled = false; }
  }
  async function refreshCredits(btn){
    var uids = scopeUids(true);
    if(!requireUids(uids, "没有可刷新余额的已启用账号")) return;
    if(btn) btn.disabled = true;
    try {
      var r = await paPost("/phanthy/credits/refresh", {uids: uids});
      reportBatch("刷新余额", uids, (r && r.results) || []);
      await refresh();
    } catch(e) { paSummary("刷新余额失败: " + paErr(e), false); paToast("刷新余额失败: " + paErr(e), "bad"); }
    finally { if(btn) btn.disabled = false; }
  }
  async function testAll(btn){
    var uids = scopeUids(true);
    if(!requireUids(uids, "没有可测试的已启用账号")) return;
    if(btn) btn.disabled = true;
    var results = [];
    try {
      for(var i = 0; i < uids.length; i++){
        var uid = uids[i];
        try {
          var rr = await paPost("/phanthy/accounts/test", {uid: uid});
          results.push(Object.assign({uid: uid}, rr || {}));
        } catch(e) { results.push({uid: uid, ok: false, error: paErr(e)}); }
      }
      reportBatch("测试", uids, results);
      await refresh();
    } finally { if(btn) btn.disabled = false; }
  }
  async function keepalive(btn){
    var uids = scopeUids(true);
    if(!requireUids(uids, "没有可保活的已启用账号")) return;
    if(btn) btn.disabled = true;
    try {
      var r = await paPost("/phanthy/keepalive", {uids: uids});
      paSummary("保活请求已发送：" + uids.length + " 个账号" + (r && r.ok === false ? "（上游未确认）" : ""), !!(r && r.ok !== false));
      paToast("保活请求已发送，" + uids.length + " 个账号", "ok");
    } catch(e) { paSummary("保活失败: " + paErr(e), false); paToast("保活失败: " + paErr(e), "bad"); }
    finally { if(btn) btn.disabled = false; }
  }
  async function clearCooldownAll(btn){
    var uids = scopeUids(false);
    if(!requireUids(uids, "没有可清除冷却的账号")) return;
    if(btn) btn.disabled = true;
    var results = [];
    try {
      for(var i = 0; i < uids.length; i++){
        var uid = uids[i];
        try {
          var r = await paPost("/phanthy/accounts/clear-cooldown", {uid: uid});
          results.push(Object.assign({uid: uid}, r || {}));
        } catch(e) { results.push({uid: uid, ok: false, error: paErr(e)}); }
      }
      reportBatch("清冷却", uids, results);
      await refresh();
    } finally { if(btn) btn.disabled = false; }
  }
  async function setAll(enable, btn){
    var uids = scopeUids(false);
    if(!requireUids(uids, "没有可" + (enable ? "启用" : "停用") + "的账号")) return;
    if(btn) btn.disabled = true;
    var results = [];
    try {
      for(var i = 0; i < uids.length; i++){
        var uid = uids[i];
        try {
          var r = await paPost("/phanthy/accounts/" + (enable ? "enable" : "disable"), {uid: uid});
          results.push(Object.assign({uid: uid}, r || {}));
        } catch(e) { results.push({uid: uid, ok: false, error: paErr(e)}); }
      }
      reportBatch(enable ? "启用" : "停用", uids, results);
      await refresh();
    } finally { if(btn) btn.disabled = false; }
  }
  async function deleteSelected(btn){
    var uids = scopeUids(false);
    if(!requireUids(uids, "没有可删除的账号")) return;
    var who = selectionUids().length ? "勾选" : "当前筛选";
    if(typeof window.confirm === "function" && !window.confirm("确定删除" + who + "的 " + uids.length + " 个 Phanthy 账号？此操作不可撤销。")) return;
    if(btn) btn.disabled = true;
    var results = [];
    try {
      for(var i = 0; i < uids.length; i++){
        var uid = uids[i];
        try {
          var r = await paPost("/phanthy/accounts/delete", {uid: uid});
          if(r && r.ok !== false) selected.delete(String(uid));
          results.push(Object.assign({uid: uid}, r || {}));
        } catch(e) { results.push({uid: uid, ok: false, error: paErr(e)}); }
      }
      reportBatch("删除", uids, results);
      await refresh();
    } finally { if(btn) btn.disabled = false; }
  }
  async function accountAction(act, uid){
    if(!uid) return;
    var label = {test: "测试", enable: "启用", disable: "停用", "clear-cooldown": "清冷却", delete: "删除"}[act] || act;
    if(act === "delete" && typeof window.confirm === "function"
      && !window.confirm("确定删除这个 Phanthy 账号？此操作不可撤销。")) return;
    try {
      var r;
      if(act === "checkin") r = await paPost("/phanthy/accounts/checkin", {uids: [uid]});
      else if(act === "credits") r = await paPost("/phanthy/credits/refresh", {uids: [uid]});
      else r = await paPost("/phanthy/accounts/" + act, {uid: uid});
      var ok = !r || r.ok !== false;
      var one = (r && Array.isArray(r.results)) ? r.results[0] : null;
      if(one && one.ok === false) ok = false;
      paSummary((ok ? label + "成功" : label + "失败") + (r && r.error ? "：" + r.error : ""), ok);
      paToast(label + (ok ? "成功" : "失败"), ok ? "ok" : "warn");
      await refresh();
    } catch(e) {
      paSummary(label + "失败: " + paErr(e), false);
      paToast(label + "失败: " + paErr(e), "bad");
    }
  }

  function filterChange(key, value){ filters[key] = value; render(); }
  function clearFilters(){
    filters = {query: "", status: "all"};
    var q = paId("phanthySearchFilter"); if(q) q.value = "";
    var s = paId("phanthyStatusFilter"); if(s) s.value = "all";
    render();
  }
  function toggleColBox(){
    var b = paId("phanthyColBox"), btn = paId("choosePhanthyCols");
    if(!b) return;
    b.hidden = !b.hidden;
    if(btn) btn.setAttribute("aria-expanded", b.hidden ? "false" : "true");
  }
  function setCol(box){
    if(!box) return;
    var key = box.getAttribute("data-phanthy-col");
    if(key && Object.prototype.hasOwnProperty.call(colVisible, key)){
      colVisible[key] = !!box.checked;
      try { window.localStorage.setItem("wb.phanthy.cols", JSON.stringify(colVisible)); } catch(e) {}
      render();
    }
  }
  function toggleSection(){
    var body = paId("phanthyAccountsBody"), btn = paId("phanthyAccountsToggle");
    if(!body) return;
    var opening = !!body.hidden;
    body.hidden = !opening;
    if(btn) btn.setAttribute("aria-expanded", opening ? "true" : "false");
  }
  function toggleAdvanced(btn){
    var box = paId("phanthyAdvancedTools");
    if(!box) return;
    var open = !box.classList.contains("is-collapsed");
    box.classList.toggle("is-collapsed", open);
    if(btn) btn.setAttribute("aria-expanded", open ? "false" : "true");
  }

  loadSettingsOnce();
  paSyncCols();
  window.PhanthyAccounts = {
    state: state,
    overview: function(){ return state.overview; },
    accounts: accounts,
    healthy: healthy,
    isLoaded: function(){ return !!state.loaded; },
    ensureLoaded: ensureLoaded,
    refresh: refresh,
    toggleSection: toggleSection,
    filterChange: filterChange,
    clearFilters: clearFilters,
    toggleColBox: toggleColBox,
    setCol: setCol,
    toggleSelection: toggleSelection,
    toggleSelAll: toggleSelAll,
    toggleAdvanced: toggleAdvanced,
    showOAuth: showOAuth,
    startOAuth: startOAuth,
    completeOAuth: completeOAuth,
    toggleImportBox: toggleImportBox,
    importJson: importJson,
    saveSettings: saveSettings,
    fillSettings: fillSettings,
    loadSettingsState: loadSettingsState,
    testConnection: testConnection,
    checkinAll: checkinAll,
    refreshCredits: refreshCredits,
    testAll: testAll,
    keepalive: keepalive,
    clearCooldownAll: clearCooldownAll,
    setAll: setAll,
    deleteSelected: deleteSelected,
    accountAction: accountAction,
    _render: render
  };
})();
