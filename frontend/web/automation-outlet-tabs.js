/* 自动化任务出口子页签：状态摘要、签到开关、随机窗口、低积分阈值与快捷动作。 */
(function(){
  function byId(id){ return document.getElementById(id); }
  function keyPart(k){ return k.charAt(0).toUpperCase()+k.slice(1); }
  var settings = null;
  var activeOutlet = "workbuddy";

  function paneEls(key){
    var cap = "auto"+keyPart(key);
    return {summary:byId(cap+"Summary"), hint:byId(cap+"Hint")};
  }
  function setHint(key, text, ok){
    var el = paneEls(key).hint; if(!el) return;
    el.textContent = text || ""; el.style.color = ok ? "var(--good)" : "var(--bad)";
  }
  async function readJson(url, options){
    var res = await fetch(url, Object.assign({credentials:"same-origin"}, options || {}));
    var body = null;
    try{ body = await res.json(); }catch(e){}
    if(!res.ok) throw new Error((body && (body.error || body.message)) || ("HTTP "+res.status));
    return body;
  }
  function windowsText(sec){
    var w = sec && sec.checkin_windows || {};
    return w;
  }
  function fmtTime(v){
    if(!v) return "—";
    try{
      return new Intl.DateTimeFormat("zh-CN", {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false}).format(new Date(Number(v)*1000));
    }catch(e){ return String(v); }
  }
  function latestCheckin(accounts){
    var best = null;
    (accounts || []).forEach(function(a){
      var c = a && a.checkin;
      if(!c) return;
      if(!best || String(c.checked_at||"") > String(best.checked_at||"")) best = c;
    });
    return best;
  }
  function nextRun(accounts){
    var vals = (accounts || []).map(function(a){ return Number(a && a.next_checkin_at || 0); }).filter(function(v){ return v > Date.now()/1000; });
    return vals.length ? Math.min.apply(null, vals) : 0;
  }
  function overviewOf(key){
    if(key === "codearts") return window.CODEARTS_OVERVIEW || null;
    if(key === "raccoon") return window.RACCOON_OVERVIEW || null;
    if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.overview) return window.QuWorkAccounts.overview() || null;
    return null;
  }
  function renderSummary(key){
    var el = paneEls(key).summary; if(!el) return;
    var ov = overviewOf(key); var st = ov && ov.stats || {};
    var accounts = ov && ov.accounts || [];
    var last = latestCheckin(accounts);
    var healthy = st.healthy != null ? st.healthy : (typeof st.healthy === "number" ? st.healthy : "—");
    el.textContent = "可用 "+healthy+"/"+(st.total != null ? st.total : accounts.length)
      + " · 下次执行 "+fmtTime(nextRun(accounts))
      + " · 上次结果 "+(last ? ((last.ok ? "成功" : "未完成")+" "+(last.checked_at||"")+(last.message ? " · "+last.message : "")) : "—");
  }
  async function loadOverview(key){
    try{
      if(key === "codearts" && typeof window.loadCodeartsOverview === "function") await window.loadCodeartsOverview(true);
      else if(key === "raccoon" && typeof window.loadRaccoonOverview === "function") await window.loadRaccoonOverview(true);
      else if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.ensureLoaded) await window.QuWorkAccounts.ensureLoaded(true);
    }catch(e){ setHint(key, "刷新状态失败："+(e.message || e), false); }
    renderSummary(key);
  }
  function applySettings(){
    if(!settings) return;
    ["codearts", "raccoon", "quwork"].forEach(function(key){
      var sec = settings[key] || {};
      var cap = "auto"+keyPart(key);
      var cb = byId(cap+"AutoCheckin");
      if(cb) cb.checked = sec.credits_auto_claim !== false && sec.credits_auto_claim !== undefined ? !!sec.credits_auto_claim : (key === "codearts" ? false : true);
    });
    ["raccoon", "quwork"].forEach(function(key){
      var cap = "auto"+keyPart(key);
      var win = (settings.checkin_windows || {})[key] || [[8,0],[22,0]];
      var hm = function(part){ return String(part[0]).padStart(2,"0")+":"+String(part[1]).padStart(2,"0"); };
      var a = byId(cap+"WindowStart"), b = byId(cap+"WindowEnd"), th = byId(cap+"LowThreshold");
      if(a) a.value = hm(win[0] || [8,0]);
      if(b) b.value = hm(win[1] || [22,0]);
      if(th) th.value = (settings.low_credit_threshold || {})[key] != null ? (settings.low_credit_threshold || {})[key] : 0;
    });
  }
  async function loadSettings(){
    try{ settings = await readJson("/settings"); applySettings(); }
    catch(e){ ["codearts","raccoon","quwork"].forEach(function(k){ setHint(k,"读取设置失败："+(e.message||e), false); }); }
  }
  async function saveOutlet(key, btn){
    if(btn) btn.disabled = true;
    try{
      var cap = "auto"+keyPart(key), only = (settings && settings[key]) || {};
      var payload = {}; payload[key] = {credits_auto_claim: !!(byId(cap+"AutoCheckin") || {}).checked};
      if(key !== "codearts"){
        payload.checkin_windows = {}; payload.checkin_windows[key] = {
          start:(byId(cap+"WindowStart") || {}).value || "08:00",
          end:(byId(cap+"WindowEnd") || {}).value || "22:00"
        };
        payload.low_credit_threshold = {}; payload.low_credit_threshold[key] =
          Number((byId(cap+"LowThreshold") || {}).value || 0);
      }
      var r = await readJson("/settings/save", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
      await loadSettings();
      setHint(key, "已保存", true);
      await loadOverview(key);
    }catch(e){ setHint(key, "保存失败："+(e.message||e), false); }
    finally{ if(btn) btn.disabled = false; }
  }
  window.automationSaveOutlet = saveOutlet;
  window.__automationSaveOutletImpl = saveOutlet;
  window.automationRunOutlet = async function(key, btn){
    if(btn) btn.disabled = true;
    try{
      if(key === "codearts" && typeof window.codeartsCheckinAll === "function") await window.codeartsCheckinAll(btn);
      else if(key === "raccoon" && typeof window.raccoonCheckinAll === "function") await window.raccoonCheckinAll(btn);
      else if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.checkinAll) await window.QuWorkAccounts.checkinAll(btn);
      await loadOverview(key);
    }catch(e){ setHint(key, "执行失败："+(e.message||e), false); }
    finally{ if(btn) btn.disabled = false; }
  };
  window.__automationRunOutletImpl = window.automationRunOutlet;
  window.automationRefreshOutlet = async function(key){ await loadOverview(key); };
  window.__automationRefreshOutletImpl = window.automationRefreshOutlet;
  window.__automationSelectAllOutletImpl = function(key){
    try{
      if(key === "codearts" && typeof window.toggleCodeartsSelAll === "function") window.toggleCodeartsSelAll({checked:true});
      else if(key === "raccoon" && typeof window.toggleRaccoonSelAll === "function") window.toggleRaccoonSelAll({checked:true});
      else if(key === "quwork" && window.QuWorkAccounts && window.QuWorkAccounts.toggleSelAll) window.QuWorkAccounts.toggleSelAll({checked:true});
      setHint(key, "已全选当前筛选结果", true);
    }catch(e){ setHint(key, "全选失败："+(e.message||e), false); }
  };
  window.__automationPauseOutletImpl = async function(key){
    var cb = byId("auto"+keyPart(key)+"AutoCheckin");
    if(cb) cb.checked = false;
    await saveOutlet(key, null);
    if(settings && settings[key]) settings[key].credits_auto_claim = false;
  };
  window.__automationShowRecordsImpl = async function(key){
    var modal = byId("automationRecordsModal");
    var body = byId("automationRecordsBody");
    var title = byId("automationRecordsTitle");
    if(!modal || !body) return;
    var label = {codearts:"CodeArts", raccoon:"小浣熊", quwork:"QuWork"}[key] || key;
    if(title) title.textContent = "运行记录 · " + label;
    body.textContent = "加载中…";
    modal.hidden = false; modal.style.display = "flex";
    await loadOverview(key);
    var accounts = ((overviewOf(key) || {}).accounts) || [];
    if(!accounts.length){ body.textContent = "暂无账号，无运行记录。"; return; }
    var lines = accounts.map(function(a){
      var c = a.checkin || {};
      var name = a.nickname || a.name || a.uid || "";
      var result = c && Object.keys(c).length ? ((c.ok === false ? "失败" : "成功") + (c.checked_at ? (" · " + c.checked_at) : "") + (c.message ? (" · " + c.message) : "")) : "暂无签到结果";
      var next = a.next_checkin_at ? (" · 下次 " + fmtTime(a.next_checkin_at)) : "";
      return name + "：" + result + next;
    });
    body.textContent = lines.join("\n");
  };
  window.__automationCloseRecordsImpl = function(){
    var modal = byId("automationRecordsModal"); if(modal){ modal.hidden = true; modal.style.display = ""; }
  };
  window.automationSwitchOutlet = async function(key){
    activeOutlet = key || "workbuddy";
    document.querySelectorAll("#automationOutletTabs [data-automation-tab]").forEach(function(b){
      var on = b.getAttribute("data-automation-tab") === activeOutlet;
      b.classList.toggle("active", on); b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll("#automationOutletTabs [data-automation-pane]").forEach(function(p){
      p.hidden = p.getAttribute("data-automation-pane") !== activeOutlet;
    });
    var page = byId("pageTasks");
    if(page){
      for(var i=0;i<page.children.length;i++){
        var child = page.children[i];
        if(child.id === "automationOutletTabs" || child.classList.contains("tw-page-head")) continue;
        if(child.dataset.autoHidden === undefined){
          child.dataset.autoHidden = child.hidden ? "1" : "0";
          child.dataset.autoDisplay = child.style.display || "";
        }
        var show = activeOutlet === "workbuddy";
        child.hidden = show ? (child.dataset.autoHidden === "1") : true;
        child.style.display = show ? (child.dataset.autoDisplay || "") : "none";
      }
    }
    if(activeOutlet !== "workbuddy") await loadOverview(activeOutlet);
  };
  window.__automationSwitchOutletImpl = window.automationSwitchOutlet;
  async function init(){
    if(!byId("automationOutletTabs")) return;
    ["btnCodeartsQuickCheckin", "btnRaccoonBulkCheckin", "btnQuworkCheckin"].forEach(function(id){
      var el = byId(id); if(el) el.hidden = true;
    });
    ["setCodeartsAutoCheckin", "setRaccoonAutoCheckin", "setRaccoonBrowserClaim",
     "setQuworkAutoClaim"].forEach(function(id){
      var el = byId(id); if(!el) return;
      el.hidden = true;
      var row = el.closest ? el.closest("label") : null;
      if(row) row.hidden = true;
    });
    await loadSettings();
    ["codearts","raccoon","quwork"].forEach(function(k){ renderSummary(k); });
    if(activeOutlet !== "workbuddy") await loadOverview(activeOutlet);
  }
  if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
