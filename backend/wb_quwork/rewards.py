# -*- coding: utf-8 -*-
"""QuWork 奖励域：daily-reward status/claim、probe、签到、调度签到与 keepalive。

结构评审 Step 4 自 wb_quwork 单文件拆出；只依赖 accounts/transport/errors 与
wb_activity（写活动历史）。旧测试的 mock.patch.object(wb_quwork, "_daily_call")
通过 _call_daily 转发兼容，原断言不削弱。
"""
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import wb_settings

from .accounts import (
    _beijing_today,
    ensure_access_token,
    load_config,
    pool_for,
    save_auth,
)
from .errors import (
    QuWorkAuthError,
    QuWorkError,
    QuWorkUnavailable,
    QuWorkUpstreamError,
)
from .transport import (
    DAILY_BASE,
    DAILY_FALLBACK_BASE,
    _DEFAULT_DAILY_BASE,
    _DEFAULT_DAILY_FALLBACK_BASE,
    _configured,
    _http_error_text,
    _open_url,
    _web_headers,
)

REWARD_STATUS_PATH = "/api/user/daily-reward/status"
REWARD_CLAIM_PATH = "/api/user/daily-reward/claim"
CHECKIN_SLACK_SECONDS = 90.0
CHECKIN_FALLBACK_SECONDS = 6 * 3600
CHECKIN_MIN_SECONDS = 60.0
_RESCUE_LOCKS = {}
_RESCUE_LOCK = threading.Lock()
_RESCUE_AFTER = {}

# ---------------------------------------------------------------------------
# 每日签到
# ---------------------------------------------------------------------------

def _daily_call(path, token, method="GET", timeout=20.0, proxy=""):
    """daily-reward 接口走桌面插件验证过的两个域名，依次试。"""
    last = None
    for base in (
            _configured("DAILY_BASE", _DEFAULT_DAILY_BASE, globals()),
            _configured("DAILY_FALLBACK_BASE", _DEFAULT_DAILY_FALLBACK_BASE, globals())):
        url = base.rstrip("/") + path
        headers = _web_headers(token, json_body=False)
        req = urllib.request.Request(url, headers=headers, method=method)
        if method == "POST":
            req.add_header("Content-Type", "application/json")
            req.data = b"{}"
        try:
            with _open_url(req, timeout, proxy=proxy) as resp:
                text = resp.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(text)
            except Exception:
                raise QuWorkUpstreamError("QuWork 签到接口返回非 JSON")
            if isinstance(parsed, dict) and parsed.get("success") is False:
                raise QuWorkError(str(parsed.get("message") or "签到失败")[:300])
            if isinstance(parsed, dict) and "data" in parsed:
                return parsed.get("data") or {}
            return parsed if isinstance(parsed, dict) else {}
        except urllib.error.HTTPError as exc:
            message = _http_error_text(exc)
            if exc.code == 401:
                raise QuWorkAuthError("QuWork 登录态已过期：%s" % message)
            last = exc
            continue
        except (urllib.error.URLError, socket.timeout, TimeoutError,
                ConnectionError, OSError) as exc:
            last = exc
            continue
    raise QuWorkUnavailable("QuWork 签到接口不可用：%s" % (last,))



_daily_call_impl = _daily_call


def _call_daily(path, token, method="GET", timeout=20.0, proxy=""):
    """调用每日签到接口，兼容旧测试 mock.patch.object(wb_quwork, "_daily_call")。

    旧单文件时代 _daily_call 与签到函数在同一模块，测试 patch facade 即生效；
    拆包后 _daily_call 归 rewards 所有。这里先看 facade 上的同名属性是否被
    替换（不是原实现就转调它），否则调本模块当前的 _daily_call（允许直接
    patch rewards._daily_call）。两条路径都不削弱原断言。
    """
    facade = sys.modules.get("wb_quwork")
    candidate = getattr(facade, "_daily_call", None) if facade is not None else None
    if candidate is not None and candidate is not _daily_call_impl:
        return candidate(path, token, method=method, timeout=timeout, proxy=proxy)
    return _daily_call(path, token, method=method, timeout=timeout, proxy=proxy)

def _checkin_delay(next_refresh_at):
    try:
        value = float(next_refresh_at or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return CHECKIN_FALLBACK_SECONDS

    def ms_of(v):
        return v * 1000 if v < 1e12 else v

    wait = ms_of(value) / 1000.0 - time.time() + CHECKIN_SLACK_SECONDS
    return max(CHECKIN_MIN_SECONDS, min(24 * 3600.0, wait))


def _wanted_uids(uid="", uids=None):
    """把 uid / uids 两种入参归一成目标 uid 集合（空集合 = 不限定）。"""
    wanted = set()
    if uid is not None and str(uid).strip():
        wanted.add(str(uid).strip())
    if isinstance(uids, str):
        if uids.strip():
            wanted.add(uids.strip())
    elif isinstance(uids, (list, tuple, set)):
        for item in uids:
            if item is not None and str(item).strip():
                wanted.add(str(item).strip())
    return wanted


def _error_result(acct, exc):
    """签到/探测异常时的统一 result 形状（与正常结果同字段）。"""
    return {
        "uid": getattr(acct, "uid", ""), "ok": False, "status": "error",
        "message": str(exc)[:200],
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        "consecutive_days": 0, "next_refresh_at": 0, "next_checkin_at": 0.0,
    }


def _status_result(acct, status):
    """把 daily-reward/status 映射成 checkin/probe 共用的 result（纯函数）。

    与 checkin 原来的分支口径一致：can_claim 优先于 claimed（真实服务端两者
    不会同时为 true；若同时出现，checkin 会去领取、probe 报 claimable）。
    状态语义：already_claimed 是唯一的 ok=True；claimable / wechat_required /
    not_claimable 都是 ok=False。不写任何账号状态。
    """
    status = status if isinstance(status, dict) else {}
    next_refresh = status.get("next_refresh_at") or 0
    consecutive = status.get("consecutive_days") or 0
    can_claim = status.get("can_claim") is True
    claimed = status.get("claimed") is True
    result = {
        "uid": acct.uid, "ok": False, "status": "unknown", "checked_at": "",
        "consecutive_days": consecutive, "next_refresh_at": next_refresh,
        "next_checkin_at": 0.0, "message": "",
    }
    if can_claim:
        result.update(status="claimable", message="今日可领，尚未领取",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
    elif claimed:
        result.update(ok=True, status="already_claimed", message="今日已签到",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
    elif status.get("wechat_required"):
        result.update(status="wechat_required",
                      message="需先绑定微信后才能领取每日积分",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
    else:
        result.update(status="not_claimable", message="服务端说现在不可领",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
    result["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    return result


def _fetch_daily_status(acct, cfg, timeout=20.0):
    """只读拉取 daily-reward/status；401 时强制续期一次重试。全程走 acct.proxy。"""
    proxy = getattr(acct, "proxy", "")
    token = ensure_access_token(acct, cfg)
    try:
        return _call_daily(REWARD_STATUS_PATH, token, timeout=timeout,
                           proxy=proxy)
    except QuWorkAuthError:
        token = ensure_access_token(acct, cfg, force=True)
        return _call_daily(REWARD_STATUS_PATH, token, timeout=timeout,
                           proxy=proxy)


def _record_checkin_activity(acct, trigger, result):
    """把一次签到尝试写进 wb_activity（realm=quwork）；失败绝不影响签到本身。"""
    try:
        import wb_activity
        wb_activity.record_attempt(acct, wb_activity.TASK_CHECKIN, trigger, result)
    except Exception:
        pass


def probe_account(acct, config=None, timeout=20.0):
    """只读探测一个账号的每日积分状态：只 GET status，不 claim、不落盘状态。"""
    cfg = config or acct.pool.config
    return _status_result(acct, _fetch_daily_status(acct, cfg, timeout))


def probe(config, uid="", uids=None):
    """POST /quwork/accounts/probe：只读探测，返回 {ok:true,total,results}。

    uid/uids 都为空时探测全部启用且开着任务的账号（同 checkin 无参批量）；
    显式给出时只探测给定账号（即使它们被停用/关了任务）。每条 result 与
    checkin 同形；顶层 ok 只表示本次探测请求成功，每号是否算成功看
    result["ok"]（仅 already_claimed=True）。探测只读不落 account.checkin，
    但每个 result 会写一条 trigger=manual 的活动历史（message 带“探测：”）。
    """
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    wanted = _wanted_uids(uid, uids)
    out = []
    for acct in list(pool.accounts):
        if wanted:
            if acct.uid not in wanted:
                continue
        elif acct.disabled or not getattr(acct, "tasks_enabled", True):
            # “全部探测”只覆盖当前可参与任务的启用账号；显式 uid/uids
            # （面板勾选/单号操作）仍可探测停用或关了任务的号。
            continue
        try:
            res = probe_account(acct, config=config)
        except Exception as exc:
            res = _error_result(acct, exc)
        out.append(res)
        # 探测也是一次对每日积分状态的尝试：按任务书写进活动历史
        # （task=checkin、trigger=manual、ok 同 result），但只读——绝不改
        # account.checkin / checked_in / next_checkin_at，也不 POST claim。
        # 记录副本的 message 加“探测：”前缀，便于和真实签到区分。
        record = dict(res)
        record["message"] = "探测：" + str(res.get("message") or "")
        _record_checkin_activity(acct, "manual", record)
    return {"ok": True, "total": len(out), "results": out}


def checkin_account(acct, config=None, timeout=20.0, trigger="scheduler"):
    """查 status；可领就 claim。更新账号状态并返回摘要。

    trigger 只用于 wb_activity：手动接口传 manual，调度器（含直接调用本函数
    的 wb_scheduler._run_quwork_checkin）默认 scheduler。每次真实尝试都记一行
    （含 claimable / already_claimed / claim_failed / 异常），写失败不影响签到。
    """
    cfg = config or acct.pool.config
    try:
        status = _fetch_daily_status(acct, cfg, timeout)
        result = _status_result(acct, status)
        if result["status"] == "claimable" and cfg.get("credits_auto_claim", True):
            proxy = getattr(acct, "proxy", "")
            token = acct.access_token()
            try:
                claim = _call_daily(REWARD_CLAIM_PATH, token, method="POST",
                                    timeout=timeout, proxy=proxy)
            except QuWorkError as exc:
                # 与旧行为一致：领取失败 next_checkin_at 归零，下一轮巡检重试。
                result.update(ok=False, status="claim_failed",
                              message=str(exc)[:200], next_checkin_at=0.0)
            else:
                points = claim.get("points") or 0
                result.update(
                    ok=True, status="claimed", points=points,
                    consecutive_days=(claim.get("consecutive_days")
                                      or result.get("consecutive_days") or 0),
                    next_checkin_at=time.time() + _checkin_delay(
                        result.get("next_refresh_at")),
                    message="签到成功 +%s 积分" % points,
                )
                acct.auth["checked_in"] = _beijing_today()
        elif result["status"] == "already_claimed":
            acct.auth["checked_in"] = _beijing_today()
        now = time.time()
        directory = (cfg.get("accounts_dir") if isinstance(cfg, dict) else cfg) or ""
        try:
            import wb_checkin_schedule as cs
            window = cs.get_window(directory, "quwork")
            jitter = wb_settings.checkin_jitter_minutes(directory, realm="quwork")
            result["next_checkin_at"] = (cs.tomorrow_slot(acct.uid, now, window, jitter)
                                         if result.get("ok") else now + 3600.0)
        except Exception:
            pass
        acct.checkin = dict(result)
        acct.next_checkin_at = float(result.get("next_checkin_at") or 0)
        acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
        acct.pool.save_state()
    except Exception as exc:
        err = _error_result(acct, exc)
        _record_checkin_activity(acct, trigger, err)
        raise
    _record_checkin_activity(acct, trigger, result)
    return result


def checkin(config, uid="", uids=None):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    wanted = _wanted_uids(uid, uids)
    out = []
    attempted = 0
    for acct in list(pool.accounts):
        if wanted:
            if acct.uid not in wanted:
                continue
        elif acct.disabled or not getattr(acct, "tasks_enabled", True):
            # 空 uid/uids 的“全部签到”跳过停用与关闭任务的账号；显式点名
            # （单签/勾选批量）仍允许，与既有单号手动操作口径一致。
            continue
        try:
            if attempted > 0:
                delay = wb_settings.sample_checkin_delay(directory, realm="quwork")
                if delay > 0:
                    time.sleep(delay)
            attempted += 1
            res = checkin_account(acct, config=config, trigger="manual")
        except Exception as exc:
            # checkin_account 已在异常路径写过活动记录，这里只把结果交给调用方。
            res = _error_result(acct, exc)
        out.append(res)
    ok = sum(1 for r in out if r.get("ok"))
    return {"ok": ok > 0, "checked": ok, "total": len(out), "results": out}


def run_due_checkins(accounts_dir):
    """调度器每次循环调用：只处理 next_checkin_at 已到点的账号。"""
    cfg = load_config(accounts_dir)
    if not cfg.get("enabled") or not cfg.get("credits_auto_claim", True):
        return 0
    pool = pool_for(accounts_dir, trigger_auto=False)
    now = time.time()
    import wb_checkin_schedule as cs
    window = cs.get_window(accounts_dir, "quwork")
    jitter = wb_settings.checkin_jitter_minutes(accounts_dir, realm="quwork")
    checked = 0
    for acct in list(pool.accounts):
        if acct.disabled or not acct.tasks_enabled:
            continue
        nxt = float(getattr(acct, "next_checkin_at", 0) or 0)
        if acct.checked_in_today() and not nxt:
            acct.next_checkin_at = cs.tomorrow_slot(acct.uid, now, window, jitter)
            continue
        if not nxt:
            nxt = cs.initial_slot(acct.uid, now, window, jitter)
        elif cs.is_midnight(nxt):
            # 旧状态里是服务端零点刷新时间：换成当天该账号自己的随机时刻。
            nxt = cs.slot_today(acct.uid, now, window, jitter)
        acct.next_checkin_at = nxt
        if now < nxt:
            continue
        try:
            res = checkin_account(acct, config=cfg, trigger="scheduler")
            if res.get("ok"):
                checked += 1
        except Exception:
            try:
                acct.next_checkin_at = now + CHECKIN_FALLBACK_SECONDS
                acct.pool.save_state()
            except Exception:
                pass
    return checked


def rescue_low_credit(config, pool, now=None):
    """派发前兜底：已知余额≤阈值且今天未签的号，串行补签一次。"""
    import wb_checkin_schedule as cs
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    now = time.time() if now is None else float(now)
    threshold = cs.low_credit_threshold(directory, "quwork")
    for acct in list(pool.accounts):
        if acct.disabled or not acct.tasks_enabled or acct.checked_in_today(now):
            continue
        credit = acct.available_credits()
        if credit is None or credit > threshold:
            continue
        key = (directory, acct.uid)
        with _RESCUE_LOCK:
            if _RESCUE_AFTER.get(key, 0) > now:
                continue
            lock = _RESCUE_LOCKS.setdefault(key, threading.Lock())
        if not lock.acquire(False):
            continue
        try:
            try:
                checkin_account(acct, config=config, timeout=10.0, trigger="manual")
                try:
                    fetch_balance(acct, config, timeout=10.0)
                except Exception:
                    pass
            except Exception:
                pass
            with _RESCUE_LOCK:
                _RESCUE_AFTER[key] = time.time() + 300.0
        finally:
            lock.release()


def keepalive(config, uids=None):
    """快到期（<1h）的 accessToken 续期。"""
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    wanted = {str(u) for u in (uids or []) if str(u).strip()}
    refreshed = 0
    for acct in list(pool.accounts):
        if acct.disabled or (wanted and acct.uid not in wanted):
            continue
        if not acct.expiring_soon():
            continue
        try:
            ensure_access_token(acct, config, force=True)
            refreshed += 1
        except Exception:
            pass
    return {"ok": True, "refreshed": refreshed}
