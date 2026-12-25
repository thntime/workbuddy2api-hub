# -*- coding: utf-8 -*-
"""QuWork 管理面 HTTP 适配：`/quwork/*` 面板接口与声明式路由表。

结构评审 Step 3 自旧 wb_quwork.py 的 handle_admin 分支链拆出。这里只做
「路径 → 处理函数」分发、payload 取值与异常到状态码的映射；业务细节仍在
wb_quwork 包的其它函数里，路由响应形状/顺序/报错文案保持逐字节一致。
"""

from collections import namedtuple

from . import (
    checkin,
    credit_detail,
    desktop_import,
    desktop_scan,
    import_credentials,
    keepalive,
    load_config,
    overview,
    phone_login,
    pool_for,
    probe,
    refresh_credits,
    refresh_models,
    send_login_code,
    set_proxy_slot,
    test,
    test_account,
    wechat_login_cancel,
    wechat_login_poll,
    wechat_login_start,
)
from .errors import QuWorkBadRequest, QuWorkError, QuWorkNotFound


_AdminCall = namedtuple("_AdminCall", "app handler cfg payload")


def _uid(call):
    """旧 handle_admin 在通用路由前的 uid 归一：str(payload.uid or "").strip()。"""
    return str(call.payload.get("uid") or "").strip()


def _pool(call):
    return pool_for(call.app.ACCOUNTS_DIR, trigger_auto=False)


def _json(call, payload):
    return call.handler._json(200, payload)


# ---- 只读/配置/登录 -------------------------------------------------------

def _route_test(call):
    return _json(call, test(call.cfg))


def _route_overview(call):
    return _json(call, overview(call.cfg, force=True))


def _route_import(call):
    return _json(call, import_credentials(call.cfg, call.payload))


def _route_login_sms_send(call):
    return _json(call, send_login_code(call.payload))


def _route_login_sms(call):
    return _json(call, phone_login(call.cfg, call.payload))


def _route_login_wechat_start(call):
    return _json(call, wechat_login_start(call.cfg))


def _route_login_wechat_poll(call):
    return _json(call, wechat_login_poll(call.cfg, call.payload))


def _route_login_wechat_cancel(call):
    return _json(call, wechat_login_cancel(call.payload))


def _route_desktop_scan(call):
    return _json(call, desktop_scan(call.cfg))


def _route_desktop_import(call):
    return _json(call, desktop_import(call.cfg, call.payload.get("paths")))


def _route_desktop_import_default(call):
    return _json(call, desktop_import(call.cfg))


# ---- 积分/签到/探测/代理槽/模型 ------------------------------------------

def _route_credits_refresh(call):
    return _json(call, refresh_credits(call.cfg, call.payload.get("uids")))


def _route_accounts_credits(call):
    payload = call.payload or {}
    refresh = payload.get("refresh") is True or str(payload.get("refresh") or "").lower() in ("1", "true", "yes")
    return _json(call, credit_detail(
        call.cfg, _uid(call), refresh=refresh,
        page=payload.get("page", 1), page_size=payload.get("page_size", 50),
        type_id=payload.get("type", 0),
        start_timestamp=payload.get("start_timestamp"),
        end_timestamp=payload.get("end_timestamp")))


def _route_checkin(call):
    return _json(call, checkin(call.cfg, _uid(call),
                               uids=call.payload.get("uids")))


def _route_probe(call):
    return _json(call, probe(call.cfg, _uid(call),
                             uids=call.payload.get("uids")))


def _route_proxy_slot(call):
    return _json(call, set_proxy_slot(
        call.cfg, _uid(call), call.payload.get("slot_id")))


def _route_reserve_credits(call):
    uid = _uid(call)
    if not uid:
        raise QuWorkBadRequest("uid is required")
    pool = _pool(call)
    acct = pool.get(uid)
    if acct is None:
        raise QuWorkNotFound("QuWork 账号不存在")
    pool.set_reserve_credits(uid, call.payload.get("reserve_credits"))
    return _json(call, {"ok": True, "uid": acct.uid,
                        "reserve_credits": acct.reserve_credits})


def _route_models_refresh(call):
    return _json(call, refresh_models(call.cfg))


# ---- 账号池操作 -----------------------------------------------------------

def _route_enable(call):
    return _json(call, {"ok": _pool(call).enable(_uid(call))})


def _route_disable(call):
    _pool(call).disable(_uid(call))
    return _json(call, {"ok": True})


def _route_delete(call):
    return _json(call, {"ok": _pool(call).remove(_uid(call))})


def _route_account_test(call):
    return _json(call, test_account(
        call.cfg, _uid(call), str(call.payload.get("model") or "")))


def _route_note(call):
    return _json(call, {"ok": _pool(call).set_note(
        _uid(call), call.payload.get("note"))})


def _route_group(call):
    return _json(call, {"ok": _pool(call).set_group(
        _uid(call), call.payload.get("group"))})


def _route_weight(call):
    return _json(call, {"ok": _pool(call).set_weight(
        _uid(call), call.payload.get("weight"))})


def _route_disabled_models(call):
    return _json(call, {"ok": _pool(call).set_disabled_models(
        _uid(call), call.payload.get("models"))})


def _route_tasks(call):
    return _json(call, {"ok": _pool(call).set_tasks_enabled(
        _uid(call), call.payload.get("enabled", True))})


def _route_clear_cooldown(call):
    return _json(call, {"ok": _pool(call).clear_cooldown(_uid(call))})


def _route_set_all(call):
    pool = _pool(call)
    enabled = bool(call.payload.get("enabled", True))
    uids = call.payload.get("uids") or []
    for target in uids:
        if enabled:
            pool.enable(target)
        else:
            pool.disable(target)
    return _json(call, {"ok": True})


def _route_delete_batch(call):
    pool = _pool(call)
    for target in call.payload.get("uids") or []:
        pool.remove(target)
    return _json(call, {"ok": True})


def _route_keepalive(call):
    return _json(call, keepalive(call.cfg, call.payload.get("uids")))


#: 声明式路由表：路径（精确匹配）→ 处理函数。两个 overview 别名指向同一项。
ROUTES = {
    "/quwork/test": _route_test,
    "/quwork/overview": _route_overview,
    "/quwork/accounts": _route_overview,
    "/quwork/accounts/import": _route_import,
    "/quwork/accounts/login/sms/send": _route_login_sms_send,
    "/quwork/accounts/login/sms": _route_login_sms,
    "/quwork/accounts/login/wechat/start": _route_login_wechat_start,
    "/quwork/accounts/login/wechat/poll": _route_login_wechat_poll,
    "/quwork/accounts/login/wechat/cancel": _route_login_wechat_cancel,
    "/quwork/desktop/scan": _route_desktop_scan,
    "/quwork/desktop/import": _route_desktop_import,
    "/quwork/desktop/import-default": _route_desktop_import_default,
    "/quwork/credits/refresh": _route_credits_refresh,
    "/quwork/accounts/credits": _route_accounts_credits,
    "/quwork/accounts/checkin": _route_checkin,
    "/quwork/accounts/probe": _route_probe,
    "/quwork/accounts/proxy-slot": _route_proxy_slot,
    "/quwork/accounts/reserve-credits": _route_reserve_credits,
    "/quwork/models/refresh": _route_models_refresh,
    "/quwork/accounts/enable": _route_enable,
    "/quwork/accounts/disable": _route_disable,
    "/quwork/accounts/delete": _route_delete,
    "/quwork/accounts/test": _route_account_test,
    "/quwork/accounts/note": _route_note,
    "/quwork/accounts/group": _route_group,
    "/quwork/accounts/weight": _route_weight,
    "/quwork/accounts/disabled-models": _route_disabled_models,
    "/quwork/accounts/tasks": _route_tasks,
    "/quwork/accounts/clear-cooldown": _route_clear_cooldown,
    "/quwork/accounts/set-all": _route_set_all,
    "/quwork/accounts/delete-batch": _route_delete_batch,
    "/quwork/keepalive": _route_keepalive,
}


def handle_admin(app, handler, path, payload):
    """`/quwork/*` 面板接口（只接受面板会话）。"""
    if not handler._panel_ok():
        return handler._error(401, "panel password required",
                              "invalid_request_error")
    cfg = load_config(app.ACCOUNTS_DIR)
    payload = payload if isinstance(payload, dict) else {}
    call = _AdminCall(app, handler, cfg, payload)
    try:
        route = ROUTES.get(path)
        if route is None:
            return handler._error(404, "unknown quwork endpoint",
                                  "invalid_request_error")
        return route(call)
    except QuWorkNotFound as exc:
        return handler._error(404, str(exc), "invalid_request_error")
    except QuWorkBadRequest as exc:
        return handler._error(400, str(exc), "invalid_request_error")
    except QuWorkError as exc:
        return handler._error(502, str(exc), "invalid_request_error")
