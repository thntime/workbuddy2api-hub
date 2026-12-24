# -*- coding: utf-8 -*-
"""QuWork 网页登录域：手机号验证码、微信扫码、桌面端登录态扫描与导入。

结构评审 Step 4 自 wb_quwork 单文件拆出；只依赖 accounts/transport/errors。
_WECHAT_LOGINS / _WECHAT_LOGINS_LOCK 是进程内登录会话表，facade re-export 的
是同一对象，测试对 Q._WECHAT_LOGINS 的原地 clear()/改条目仍生效。
"""
import hashlib
import json
import os
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .accounts import (
    _first_text,
    _sanitize_auth_doc,
    _strip_bearer,
    import_credentials,
    parse_credit,
    pool_for,
    save_auth,
)
from .errors import (
    QuWorkBadRequest,
    QuWorkError,
    QuWorkNotFound,
    QuWorkUnavailable,
    QuWorkUpstreamError,
)
from .transport import (
    ACCOUNT_BASE,
    WEB_ENV,
    WEB_USER_AGENT,
    WEB_VERSION,
    _DEFAULT_ACCOUNT_BASE,
    _DEFAULT_WEB_ENV,
    _DEFAULT_WEB_USER_AGENT,
    _DEFAULT_WEB_VERSION,
    _configured,
    _expiry_ms,
    _http_error_text,
    fetch_latest_token,
    fetch_self,
)

# 网页版登录（手机号 / 微信扫码）。这两个接口与 Chat 前端 runtimeConfig 里的
# account.paths 一致；验证码登录走 client/login，二维码登录走微信 qrconnect
# 的公开 long-poll 流程，最终再换 QuWork 的 share ticket。
LOGIN_SEND_CODE_PATH = "/api/sendVerifyCode"
LOGIN_PHONE_PATH = "/api/user/client/login"
LOGIN_WECHAT_EXCHANGE_PATH = "/api/oauth/wechat/share/exchange"
LOGIN_PHONE_PLATFORM = "qurvis"
LOGIN_CHANNEL_ID = "quwork_chat"
LOGIN_WECHAT_APP_ID = "wxac3315fe86ebb901"
LOGIN_WECHAT_AUTH_URL = "https://open.weixin.qq.com/connect/qrconnect"
LOGIN_WECHAT_QRCODE_URL = "https://open.weixin.qq.com/connect/qrcode/"
LOGIN_WECHAT_LONGPOLL_URL = "https://long.open.weixin.qq.com/connect/l/qrconnect"
LOGIN_WECHAT_REDIRECT_URI = (
    "https://llm.rrzu.com/api/oauth/wechat/share/callback/quwork-chat-prod")
LOGIN_WECHAT_TTL_SECONDS = 300.0
LOGIN_POLL_TIMEOUT_SECONDS = 30.0


_WECHAT_LOGINS = {}
_WECHAT_LOGINS_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 网页版直接登录：手机号 + 短信验证码 / 微信扫码
# ---------------------------------------------------------------------------

_LOGIN_SETTING_DEFAULTS = {
    "LOGIN_WECHAT_AUTH_URL": LOGIN_WECHAT_AUTH_URL,
    "LOGIN_WECHAT_QRCODE_URL": LOGIN_WECHAT_QRCODE_URL,
    "LOGIN_WECHAT_LONGPOLL_URL": LOGIN_WECHAT_LONGPOLL_URL,
    "LOGIN_WECHAT_REDIRECT_URI": LOGIN_WECHAT_REDIRECT_URI,
    "LOGIN_WECHAT_APP_ID": LOGIN_WECHAT_APP_ID,
    "LOGIN_WECHAT_TTL_SECONDS": LOGIN_WECHAT_TTL_SECONDS,
    "LOGIN_POLL_TIMEOUT_SECONDS": LOGIN_POLL_TIMEOUT_SECONDS,
}


def _login_setting(name):
    """登录 URL/参数允许旧 facade 覆盖（mock.patch.object(wb_quwork, ...)）。"""
    return _configured(name, _LOGIN_SETTING_DEFAULTS[name], globals())


class _WeChatNoRedirect(urllib.request.HTTPRedirectHandler):
    """停止在微信回跳的 302 上：Location 的 #ticket 才是要用的登录票据。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _login_request_json(url, method="GET", body=None, form=None, timeout=20.0):
    """调 QuWork 登录接口并解析 JSON；不打印、不保存响应里的 token。"""
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": _configured("WEB_USER_AGENT", _DEFAULT_WEB_USER_AGENT, globals()),
        "X-QuWork-Chat-Env": _configured("WEB_ENV", _DEFAULT_WEB_ENV, globals()),
        "X-QuWork-Chat-Version": _configured("WEB_VERSION", _DEFAULT_WEB_VERSION, globals()),
        "X-Request-Id": secrets.token_hex(16),
        "Accept-Language": "zh-CN",
        "Origin": "https://quwork.cn",
        "Referer": "https://quwork.cn/chat/",
    }
    payload = None
    if form is not None:
        payload = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        message = _http_error_text(exc)
        raise QuWorkUpstreamError(
            "QuWork 登录接口 HTTP %d: %s" % (exc.code, message), status=exc.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            OSError) as exc:
        raise QuWorkUnavailable("连不上 QuWork 登录接口：%s" % (exc,))
    try:
        parsed = json.loads(text)
    except Exception:
        raise QuWorkUpstreamError("QuWork 登录接口返回了非 JSON")
    if not isinstance(parsed, dict):
        raise QuWorkUpstreamError("QuWork 登录接口返回结构不是对象")
    return parsed


def _login_data(parsed, fallback="QuWork 登录失败"):
    """把 `{success:true,data:...}` 解成 data；业务失败用 400 返回给面板。"""
    if parsed.get("success") is not True:
        raise QuWorkBadRequest(str(parsed.get("message") or fallback)[:300])
    return parsed.get("data")


def _login_api_post(path, body=None, form=False, timeout=20.0):
    return _login_request_json(
        _configured("ACCOUNT_BASE", _DEFAULT_ACCOUNT_BASE, globals()).rstrip("/") + path,
        "POST", body=body, form=body if form else None,
        timeout=timeout)


def _login_phone(raw):
    phone = re.sub(r"\D", "", str(raw or ""))
    if phone.startswith("86") and len(phone) == 13:
        phone = phone[2:]
    if not re.fullmatch(r"1[3-9]\d{9}", phone):
        raise QuWorkBadRequest("请输入正确的 11 位手机号")
    return phone


def _login_code(raw):
    code = str(raw or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        raise QuWorkBadRequest("请输入正确的短信验证码")
    return code


def send_login_code(payload):
    """POST /quwork/accounts/login/sms/send：向 QuWork 请求登录短信验证码。"""
    payload = payload if isinstance(payload, dict) else {}
    phone = _login_phone(payload.get("phone"))
    captcha = str(payload.get("aliyun_captcha") or payload.get("captcha") or "").strip()
    path = LOGIN_SEND_CODE_PATH
    if captcha:
        path += "?" + urllib.parse.urlencode({"aliyun_captcha": captcha[:4096]})
    parsed = _login_api_post(path, {"phone": phone, "type": "login"}, form=True)
    _login_data(parsed, "验证码发送失败")
    return {"ok": True, "message": str(parsed.get("message") or "验证码已发送")[:120],
            "cooldown": 60}


def _login_auth_doc(data):
    """把手机号/微信登录返回的一组 {token, expire, llm_token, user} 归一成导入文档。"""
    if not isinstance(data, dict):
        raise QuWorkError("QuWork 登录响应结构不是对象")
    token = _strip_bearer(_first_text(data, ("token", "accessToken", "access_token")))
    if not token:
        raise QuWorkError("QuWork 登录响应没有 token")
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    user = dict(user)
    # 手机号登录返回的 user 是 snake_case；_sanitize_auth_doc 只认 displayName/avatarUrl。
    if not user.get("displayName"):
        user["displayName"] = (_first_text(user, ("display_name", "nickname", "name"))
                               or _first_text(user, ("username", "phone")))
    if not user.get("avatarUrl"):
        user["avatarUrl"] = _first_text(user, ("avatar", "avatar_url"))
    sess = {
        "access_token": token,
        "llm_token": _first_text(data, ("llm_token", "llmToken")),
        "expires_at": _expiry_ms(data.get("expire") or data.get("expiresAt"), token),
        "user": user,
    }
    doc = _sanitize_auth_doc(sess)
    if doc is None:
        raise QuWorkError("QuWork 登录响应不是有效的登录态")
    return doc


def _complete_login_account(config, data, method):
    """登录成功后取 user/self 与 model key，走和导入完全相同的 pool.add 路径。"""
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    doc = _login_auth_doc(data)
    token = doc["access_token"]
    me = fetch_self(token)
    uid = (_first_text(me, ("id", "uid", "user_id", "userId"))
           or _first_text(doc, ("uid",)) or doc.get("uid"))
    if uid:
        doc["uid"] = str(uid)
    if not doc.get("phone"):
        doc["phone"] = _first_text(me, ("phone",))
    if (not doc.get("nickname") or doc.get("nickname") == doc.get("uid")):
        doc["nickname"] = (_first_text(me, ("displayName", "display_name", "nickname",
                                             "username"))
                           or doc.get("nickname") or str(uid or ""))
    if not doc.get("llm_token"):
        doc["llm_token"] = fetch_latest_token(token)
    total, detail = parse_credit(me)
    if total is not None:
        doc["credit"] = total
    doc["credit_detail"] = detail
    doc["credit_at"] = time.time()
    doc["login_method"] = method
    doc["created_at"] = doc.get("created_at") or time.time()
    doc["updated_at"] = time.time()
    acct = pool_for(directory, trigger_auto=False).add(doc)
    return acct.view()


def _wechat_login_public(session):
    """只暴露给面板的字段；微信 wechat_token、uuid 与 state 永不回显。"""
    out = {
        "ok": True,
        "session_id": session["id"],
        "status": session["status"],
        "message": session.get("message") or "",
        "expires_in": max(0, int(session["expires_at"] - time.time())),
    }
    if session.get("account"):
        out["account"] = session["account"]
    return out


def _purge_wechat_logins(now=None):
    now = time.time() if now is None else float(now)
    with _WECHAT_LOGINS_LOCK:
        for sid, session in list(_WECHAT_LOGINS.items()):
            if session.get("busy"):
                continue
            if now - float(session.get("created_at") or 0) > max(600.0, _login_setting("LOGIN_WECHAT_TTL_SECONDS") + 60):
                _WECHAT_LOGINS.pop(sid, None)


def _wechat_authorize_uuid(state, timeout=20.0):
    """打开微信 qrconnect 页面并从 HTML 里取下本次扫码的 uuid。

    WeChat 官方页面的二维码由 uuid 生成，之后用 long.open.weixin.qq.com 的
    /connect/l/qrconnect 返回 window.wx_errcode（404 已扫码，405 已确认+wx_code）。
    这两步都不需要浏览器 cookie；扫码确认只需用户用手机微信完成。
    """
    query = urllib.parse.urlencode({
        "appid": _login_setting("LOGIN_WECHAT_APP_ID"),
        "redirect_uri": _login_setting("LOGIN_WECHAT_REDIRECT_URI"),
        "response_type": "code",
        "scope": "snsapi_login",
        "state": state,
    })
    req = urllib.request.Request(
        _login_setting("LOGIN_WECHAT_AUTH_URL") + "?" + query,
        headers={"User-Agent": _configured("WEB_USER_AGENT", _DEFAULT_WEB_USER_AGENT, globals()), "Accept": "text/html,application/xhtml+xml"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise QuWorkUpstreamError("微信登录授权页 HTTP %d" % exc.code, status=exc.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            OSError) as exc:
        raise QuWorkUnavailable("连不上微信登录授权页：%s" % (exc,))
    match = re.search(r"qrconnect\?uuid=([A-Za-z0-9_-]{8,64})", html)
    if not match:
        raise QuWorkUpstreamError("微信登录页没有返回二维码 uuid")
    return match.group(1)


def _wechat_long_poll(uuid, last=None, timeout=None):
    """一次微信 qrconnect long-poll：返回 (errcode, wx_code)。"""
    params = {"uuid": uuid}
    if last:
        params["last"] = str(last)
    params["_"] = str(int(time.time() * 1000))
    url = _login_setting("LOGIN_WECHAT_LONGPOLL_URL") + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": _configured("WEB_USER_AGENT", _DEFAULT_WEB_USER_AGENT, globals()),
        "Accept": "*/*",
        "Referer": "https://open.weixin.qq.com/",
    })
    try:
        with urllib.request.urlopen(
                req, timeout=timeout or _login_setting("LOGIN_POLL_TIMEOUT_SECONDS")) as resp:
            text = resp.read(1024 * 64).decode("utf-8", "replace")
    except (socket.timeout, TimeoutError):
        # 微信的 long-poll 超时等价于 408：这次没变化，调用方稍后再问。
        return 408, ""
    except urllib.error.HTTPError as exc:
        raise QuWorkUpstreamError("微信扫码状态接口 HTTP %d" % exc.code, status=exc.code)
    except (urllib.error.URLError, ConnectionError, OSError) as exc:
        raise QuWorkUnavailable("连不上微信扫码状态接口：%s" % (exc,))
    code_match = re.search(r"wx_errcode\s*=\s*['\"]?(-?\d+)", text)
    if not code_match:
        raise QuWorkUpstreamError("微信扫码状态接口返回无法解析")
    code_value = int(code_match.group(1))
    wx_match = re.search(r"wx_code\s*=\s*['\"]([^'\"]*)['\"]", text)
    return code_value, (wx_match.group(1) if wx_match else "")


def _wechat_relay_location(code, state, timeout=20.0):
    """回调 relay 只返回 302；#ticket=... 才是 QuWork 的微信登录票据。"""
    url = _login_setting("LOGIN_WECHAT_REDIRECT_URI") + "?" + urllib.parse.urlencode(
        {"code": code, "state": state})
    opener = urllib.request.build_opener(_WeChatNoRedirect)
    req = urllib.request.Request(url, headers={
        "User-Agent": _configured("WEB_USER_AGENT", _DEFAULT_WEB_USER_AGENT, globals()),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            location = resp.headers.get("Location", "")
            resp.read(1024)
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise QuWorkUpstreamError("微信登录回跳 HTTP %d: %s" % (
                exc.code, _http_error_text(exc)), status=exc.code)
        status = exc.code
        location = exc.headers.get("Location", "")
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            OSError) as exc:
        raise QuWorkUnavailable("微信登录回跳失败：%s" % (exc,))
    if status not in (301, 302, 303, 307, 308) or not location:
        raise QuWorkUpstreamError("微信登录回跳没有返回登录票据")
    return location


def _wechat_callback_values(location):
    parsed = urllib.parse.urlsplit(location)
    values = {}
    if parsed.fragment:
        values.update(dict(urllib.parse.parse_qsl(parsed.fragment, keep_blank_values=True)))
    if parsed.query:
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
            values.setdefault(key, value)
    return values


_WECHAT_ERROR_TEXT = {
    "invalid_state": "微信授权信息已失效，请重新扫码",
    "missing_code": "微信授权信息已失效，请重新扫码",
    "user_disabled": "该微信账号已被禁止登录",
    "system_busy": "微信登录服务繁忙，请稍后重试",
    "wechat_exchange_failed": "微信登录票据交换失败，请重新扫码",
}


def _wechat_exchange_code(code, state):
    """code -> 回跳 302 的 #ticket -> 换 QuWork Chat 登录态（不打印 token）。"""
    if not code:
        raise QuWorkBadRequest("微信扫码登录没有返回授权码，请重新扫码")
    location = _wechat_relay_location(code, state)
    values = _wechat_callback_values(location)
    if values.get("error"):
        raise QuWorkBadRequest(_WECHAT_ERROR_TEXT.get(
            str(values.get("error")), "微信登录失败，请重新扫码"))
    if values.get("state") and values.get("state") != state:
        raise QuWorkBadRequest("微信登录状态不匹配，请重新扫码")
    ticket = str(values.get("ticket") or "").strip()
    if not ticket:
        raise QuWorkBadRequest("微信登录没有返回登录票据，请重新扫码")
    parsed = _login_api_post(
        LOGIN_WECHAT_EXCHANGE_PATH,
        {"ticket": ticket, "state": state, "channelId": LOGIN_CHANNEL_ID})
    data = _login_data(parsed, "微信登录失败，请重新扫码")
    if not isinstance(data, dict):
        raise QuWorkError("微信登录响应结构不是对象")
    return data


def wechat_login_start(config=None):
    """开始一次微信扫码登录：取 uuid，返回官方二维码图片地址与会话号。"""
    _purge_wechat_logins()
    state = secrets.token_hex(16)
    uuid = _wechat_authorize_uuid(state)
    sid = secrets.token_urlsafe(18)
    now = time.time()
    session = {
        "id": sid,
        "state": state,
        "uuid": uuid,
        "created_at": now,
        "expires_at": now + _login_setting("LOGIN_WECHAT_TTL_SECONDS"),
        "status": "pending",
        "message": "请用微信扫码，并在手机上确认登录",
        "qr_image_url": _login_setting("LOGIN_WECHAT_QRCODE_URL") + uuid,
        "last": None,
        "busy": False,
        "wechat_token": "",
        "account": None,
    }
    with _WECHAT_LOGINS_LOCK:
        _WECHAT_LOGINS[sid] = session
        out = _wechat_login_public(session)
    out["qr_image_url"] = session["qr_image_url"]
    return out


def _wechat_session(session_id):
    sid = str(session_id or "").strip()
    if not sid:
        raise QuWorkBadRequest("缺少微信登录会话号")
    with _WECHAT_LOGINS_LOCK:
        session = _WECHAT_LOGINS.get(sid)
    if session is None:
        raise QuWorkNotFound("微信登录会话不存在或已过期，请重新生成二维码")
    return session


def wechat_login_poll(config, payload):
    """长轮询微信扫码状态；405 后自动换 ticket + QuWork 登录态并入库。"""
    payload = payload if isinstance(payload, dict) else {}
    session = _wechat_session(payload.get("session_id"))
    sid = session["id"]
    with _WECHAT_LOGINS_LOCK:
        if session["status"] in ("success", "need_bind", "error", "expired"):
            return _wechat_login_public(session)
        if time.time() >= session["expires_at"]:
            session["status"] = "expired"
            session["message"] = "二维码已过期，请刷新二维码"
            return _wechat_login_public(session)
        if session.get("busy"):
            return _wechat_login_public(session)
        session["busy"] = True
        uuid = session["uuid"]
        state = session["state"]
        last = session.get("last")
    try:
        errcode, wx_code = _wechat_long_poll(uuid, last=last)
        with _WECHAT_LOGINS_LOCK:
            live = _WECHAT_LOGINS.get(sid)
            if live is not session:
                raise QuWorkNotFound("微信登录会话已失效，请重新生成二维码")
            if errcode == 405:
                if not wx_code:
                    session["status"] = "error"
                    session["message"] = "微信确认登录但没有返回授权码，请重新扫码"
                else:
                    try:
                        data = _wechat_exchange_code(wx_code, state)
                    except QuWorkError as exc:
                        session["status"] = "error"
                        session["message"] = str(exc)[:300]
                    else:
                        if data.get("bind_type") == "need_bind" and data.get("wechat_token"):
                            session["status"] = "need_bind"
                            session["wechat_token"] = str(data["wechat_token"])
                            session["message"] = (
                                "该微信尚未绑定 QuWork 账号，请用手机号验证码登录完成绑定")
                        else:
                            try:
                                session["account"] = _complete_login_account(
                                    config, data, "wechat")
                            except QuWorkError as exc:
                                session["status"] = "error"
                                session["message"] = str(exc)[:300]
                            else:
                                session["status"] = "success"
                                session["message"] = "微信登录成功，已加入账号池"
            elif errcode == 404:
                session["status"] = "scanned"
                session["message"] = "已扫码，请在手机上确认登录"
                session["last"] = 404
            elif errcode == 408:
                session["last"] = None
                if session["status"] != "scanned":
                    session["message"] = "请用微信扫码，并在手机上确认登录"
            elif errcode == 403:
                session["status"] = "scanned"
                session["message"] = "已取消授权；可重新扫码，或刷新二维码"
                session["last"] = 403
            elif errcode == 402:
                session["status"] = "expired"
                session["message"] = "二维码已失效，请刷新二维码"
            else:
                session["status"] = "error"
                session["message"] = "微信扫码状态异常（%d），请刷新二维码" % errcode
            session["busy"] = False
            return _wechat_login_public(session)
    except QuWorkError as exc:
        with _WECHAT_LOGINS_LOCK:
            session["status"] = "error"
            session["message"] = str(exc)[:300]
            session["busy"] = False
        return _wechat_login_public(session)
    except Exception as exc:  # noqa: BLE001 - 面板要拿到可读错误并停止轮询
        with _WECHAT_LOGINS_LOCK:
            session["status"] = "error"
            session["message"] = "微信登录状态查询失败：%s" % str(exc)[:200]
            session["busy"] = False
        return _wechat_login_public(session)
    finally:
        with _WECHAT_LOGINS_LOCK:
            if _WECHAT_LOGINS.get(sid) is session:
                session["busy"] = False


def phone_login(config, payload):
    """手机号 + 短信验证码直接登录并入库；可带 need_bind 的微信会话完成绑定。"""
    payload = payload if isinstance(payload, dict) else {}
    phone = _login_phone(payload.get("phone"))
    code = _login_code(payload.get("verification_code") or payload.get("code"))
    wechat_sid = str(payload.get("wechat_session_id") or "").strip()
    wechat_token = ""
    wechat_session = None
    if wechat_sid:
        wechat_session = _wechat_session(wechat_sid)
        # 只有刚才扫码确认为 need_bind 的会话才能提供绑定 token。
        if wechat_session.get("status") == "need_bind":
            wechat_token = str(wechat_session.get("wechat_token") or "")
    device_identifier = hashlib.sha256(
        ("quwork-device-v1|" + phone).encode("utf-8")).hexdigest()
    body = {
        "phone": phone,
        "verification_code": code,
        "platform": LOGIN_PHONE_PLATFORM,
        "device_identifier": device_identifier,
        "device_uuid": "",
        "channelId": LOGIN_CHANNEL_ID,
    }
    if wechat_token:
        body["wechat_token"] = wechat_token
    parsed = _login_api_post(LOGIN_PHONE_PATH, body)
    data = _login_data(parsed, "手机号登录失败")
    account = _complete_login_account(config, data, "phone")
    try:
        directory = config.get("accounts_dir") if isinstance(config, dict) else config
        acct = pool_for(directory, trigger_auto=False).get(str(account.get("uid") or ""))
        if acct is not None and acct.auth.get("device_identifier") != device_identifier:
            acct.auth["device_identifier"] = device_identifier
            acct.auth = save_auth(directory, acct.auth)
    except Exception:
        pass
    if wechat_session is not None:
        with _WECHAT_LOGINS_LOCK:
            if wechat_sid in _WECHAT_LOGINS:
                wechat_session = _WECHAT_LOGINS[wechat_sid]
                if wechat_token:
                    wechat_session["status"] = "success"
                    wechat_session["message"] = "微信绑定并登录成功，已加入账号池"
                    wechat_session["wechat_token"] = ""
                    wechat_session["account"] = account
    return {"ok": True, "message": "登录成功，已加入账号池", "account": account}


def wechat_login_cancel(payload):
    payload = payload if isinstance(payload, dict) else {}
    sid = str(payload.get("session_id") or "").strip()
    with _WECHAT_LOGINS_LOCK:
        _WECHAT_LOGINS.pop(sid, None)
    return {"ok": True}


def desktop_scan(config):
    """只读扫描桌面版 QuWork 的落盘凭据（保留给旧插件路径）。"""
    result = {"found": False, "paths": []}
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".qurwork-desktop-dsh", ".dsh", ".credentials.yaml"),
        os.path.join(os.environ.get("APPDATA", ""), "qurwork-desktop",
                     "qurwork-desktop.sqlite"),
    ]
    for path in candidates:
        if os.path.exists(path):
            result["found"] = True
            result["paths"].append(path)
    return result


def _desktop_default_paths():
    home = os.path.expanduser("~")
    return [
        os.path.join(home, ".qurwork-desktop-dsh", ".dsh", ".credentials.yaml"),
        os.path.join(os.environ.get("APPDATA", ""), "quwork-desktop",
                     "quwork-desktop.sqlite"),
    ]


def _read_credentials_yaml(path):
    """从 dsh-connect-quwork 的 credentials.yaml 里取 QURIVS_LLM_API_KEY。只读。"""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return ""
    try:
        doc = json.loads(text)
        stack = [doc]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if isinstance(item.get("QURIVS_LLM_API_KEY"), str):
                    return item["QURIVS_LLM_API_KEY"].strip()
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    except Exception:
        pass
    match = re.search(
        r"QURIVS_LLM_API_KEY\s*:\s*[\"']?([^\s\"'#]+)", text)
    if match:
        return match.group(1).strip()
    match = re.search(r"\bsk-[A-Za-z0-9._\-]{8,}", text)
    return match.group(0) if match else ""


def _find_json_field(obj, names, depth=0):
    if depth > 6 or obj is None:
        return ""
    if isinstance(obj, dict):
        for name in names:
            value = obj.get(name)
            if isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
        for value in obj.values():
            found = _find_json_field(value, names, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_json_field(value, names, depth + 1)
            if found:
                return found
    return ""


def _read_desktop_sqlite(path):
    """只读读取桌面版 auth_session 的 session_json（含 accessToken）。"""
    from pathlib import Path
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3)
    try:
        conn.row_factory = sqlite3.Row
        names = [str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        preferred = [n for n in names if "auth" in n.lower() or "session" in n.lower()]
        preferred += [n for n in names if n not in preferred]
        for table in preferred:
            try:
                columns = [str(row[1]) for row in conn.execute(
                    "PRAGMA table_info(\"%s\")" % table.replace('"', '""'))]
            except Exception:
                continue
            wanted = [c for c in columns if "json" in c.lower() or "token" in c.lower()
                      or "session" in c.lower()]
            if not wanted:
                continue
            for column in wanted:
                try:
                    rows = conn.execute(
                        "SELECT \"%s\" FROM \"%s\" ORDER BY rowid DESC LIMIT 20"
                        % (column.replace('"', '""'), table.replace('"', '""'))).fetchall()
                except Exception:
                    continue
                for row in rows:
                    raw = row[0]
                    if isinstance(raw, (bytes, bytearray)):
                        try:
                            raw = bytes(raw).decode("utf-8", "replace")
                        except Exception:
                            continue
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    try:
                        doc = json.loads(raw)
                    except Exception:
                        # 列本身可能直接就是 accessToken
                        if candidate_looks_like_token(raw):
                            return {"accessToken": raw.strip()}
                        continue
                    found = _find_json_field(
                        doc, ("accessToken", "access_token", "access"))
                    if found:
                        out = {"accessToken": found}
                        expires = _find_json_field(
                            doc, ("expiresAt", "expires_at", "expire"))
                        if expires:
                            out["expiresAt"] = expires
                        user = doc.get("user") if isinstance(doc, dict) else None
                        if isinstance(user, dict):
                            out["user"] = user
                        llm = _find_json_field(doc, ("llmToken", "llm_token"))
                        if llm:
                            out["llmToken"] = llm
                        return out
    finally:
        conn.close()
    return {}


def candidate_looks_like_token(text):
    text = str(text or "").strip()
    return len(text) >= 16 and (" " not in text) and ("\n" not in text)


def desktop_import(config, paths=None):
    """本机 QuWork 文件只读导入：credentials.yaml + auth_session SQLite。

    只读打开，不写回任何桌面文件；任何缺失/读取失败都会落在 errors 里。
    """
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    candidates = list(paths) if isinstance(paths, (list, tuple)) and paths else \
        _desktop_default_paths()
    searched = []
    llm_token = ""
    session = {}
    read_errors = []
    for path in candidates:
        path = str(path or "")
        if not path:
            continue
        searched.append(path)
        if not os.path.exists(path):
            continue
        lower = path.lower()
        try:
            if lower.endswith(".sqlite") or lower.endswith(".db"):
                data = _read_desktop_sqlite(path)
                if data.get("accessToken"):
                    session = data
                if data.get("llmToken"):
                    llm_token = data["llmToken"]
            else:
                key = _read_credentials_yaml(path)
                if key:
                    llm_token = key
        except Exception as exc:
            read_errors.append("read %s: %s" % (os.path.basename(path), str(exc)[:160]))
    if not session:
        return {"ok": False, "imported": [], "searched": searched,
                "errors": read_errors or ["没找到 QuWork 桌面版浏览器/网页登录态"]}
    doc = dict(session)
    if llm_token:
        doc["llmToken"] = llm_token
    result = import_credentials(config, [doc])
    result["searched"] = searched
    if read_errors:
        result.setdefault("warnings", []).extend(read_errors)
    return result
