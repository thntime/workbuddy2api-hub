# -*- coding: utf-8 -*-
"""QuWork 传输层：上游 HTTP 基址、headers、opener、账号 API 调用与 token 续期。

结构评审 Step 3 自旧 wb_quwork.py 原样拆出；不包含业务状态（账号池/签到/
聊天逻辑仍在 wb_quwork 包内）。`_open_url` 的空 proxy 分支保留旧语义：
走 urllib.request.urlopen（环境代理），非空 proxy 才用 wb_outbound 的缓存
opener；Raccoon/CodeArts 的 forced-direct 空代理语义不在这里。
"""

import base64
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

import wb_outbound

from .errors import (
    QuWorkAuthError,
    QuWorkError,
    QuWorkNotFound,
    QuWorkUnavailable,
    QuWorkUpstreamError,
)


ACCOUNT_BASE = os.environ.get("WB_QUWORK_ACCOUNT_BASE") or "https://platform.quwork.cn"
LLM_BASE = os.environ.get("WB_QUWORK_LLM_BASE") or "https://llm.quwork.cn"
DAILY_BASE = os.environ.get("WB_QUWORK_DAILY_BASE") or "https://llm.rrzu.com"
DAILY_FALLBACK_BASE = (os.environ.get("WB_QUWORK_DAILY_FALLBACK_BASE")
                       or "https://qurwork-llm.rrzu.com")

SELF_PATH = "/api/user/self"
LATEST_TOKEN_PATH = "/api/user/latest-token"
REFRESH_PATH = "/api/user/refresh"
USAGE_LOG_PATH = "/api/log/self/usage"
CHAT_PATH = "/v1/chat/completions"

WEB_VERSION = "1.0"
WEB_ENV = "prod"
# quwork 的 istio 网关对没有浏览器 UA 的请求直接回 405 HTML；这不是鉴权失败，
# 所以所有账号 API 与模型网关请求都必须带一个浏览器 UA。
WEB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0"
)
# 记录 import 时的默认值：旧单文件时代测试/调用方可以直接改 wb_quwork
# 模块属性（如 Q.ACCOUNT_BASE / Q.WEB_USER_AGENT）。包化后这些常量归
# transport 所有，下面的 _configured 让 facade 上的覆盖仍然生效。
_DEFAULT_ACCOUNT_BASE = ACCOUNT_BASE
_DEFAULT_LLM_BASE = LLM_BASE
_DEFAULT_DAILY_BASE = DAILY_BASE
_DEFAULT_DAILY_FALLBACK_BASE = DAILY_FALLBACK_BASE
_DEFAULT_WEB_VERSION = WEB_VERSION
_DEFAULT_WEB_ENV = WEB_ENV
_DEFAULT_WEB_USER_AGENT = WEB_USER_AGENT


def _configured(name, default, namespace=None):
    """同时兼容「改 facade」与「改 transport/子模块」两种覆盖方式。"""
    module = sys.modules.get("wb_quwork")
    if module is not None:
        value = getattr(module, name, None)
        if value is not None and value != default:
            return value
    scope = globals() if namespace is None else namespace
    return scope.get(name, default)

# 账号绑定的代理槽 → 共享缓存 opener。HTTP(S) 代理交给 urllib.ProxyHandler，
# SOCKS5(S) 交给 wb_socks5 的自定义 handler；缓存与 wb_raccoon / wb_codearts
# 共用 backend/wb_outbound.py 的实现。空串的直接 opener 与旧行为一致。
_OPENER_CACHE = wb_outbound.OPENER_CACHE
_OPENER_LOCK = wb_outbound.OPENER_LOCK
_DIRECT_OPENER = wb_outbound.DIRECT_OPENER


def _jwt_payload(token):
    try:
        parts = str(token or "").split(".")
        if len(parts) < 2:
            return None
        segment = parts[1].replace("-", "+").replace("_", "/")
        segment += "=" * (-len(segment) % 4)
        parsed = json.loads(base64.b64decode(segment.encode("ascii")).decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _jwt_expiry_ms(token):
    payload = _jwt_payload(token) or {}
    try:
        exp = float(payload.get("exp") or 0)
    except (TypeError, ValueError):
        return 0
    return int(exp * 1000) if exp > 1000000000 else int(exp)


def _jwt_uid(token):
    payload = _jwt_payload(token) or {}
    for key in ("sub", "user_id", "uid", "id"):
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _expiry_ms(value, token=""):
    """把服务端返回的 expire/expiresAt 统一成毫秒；缺省用 JWT exp。"""
    try:
        number = float(value)
        if number > 0:
            return int(number * 1000) if number < 1e12 else int(number)
    except (TypeError, ValueError):
        pass
    return _jwt_expiry_ms(token)


def _web_headers(token, json_body=False, accept="application/json"):
    headers = {
        "Accept": accept,
        "Authorization": "Bearer " + str(token or ""),
        "User-Agent": _configured("WEB_USER_AGENT", _DEFAULT_WEB_USER_AGENT),
        "X-QuWork-Chat-Env": _configured("WEB_ENV", _DEFAULT_WEB_ENV),
        "X-QuWork-Chat-Version": _configured("WEB_VERSION", _DEFAULT_WEB_VERSION),
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _http_error_text(exc):
    try:
        raw = exc.read(4096)
        text = raw.decode("utf-8", "replace")
    except Exception:
        text = ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            message = parsed.get("message") or parsed.get("msg") or ""
            if not message and isinstance(parsed.get("error"), dict):
                message = parsed["error"].get("message") or ""
            if not message and isinstance(parsed.get("data"), dict):
                message = parsed["data"].get("message") or ""
            if message:
                return str(message)[:300]
    except Exception:
        pass
    return (text or str(exc))[:300]


def _opener(proxy=""):
    """按代理 URL 取缓存的 opener；空串返回 forced-direct opener（旧行为）。"""
    proxy = str(proxy or "").strip()
    if not proxy:
        return _DIRECT_OPENER
    # wb_quwork 旧实现在 SOCKS URL 畸形时回退 urllib.ProxyHandler；
    # Raccoon/CodeArts 保持严格 wb_socks5 行为，用 fallback_urllib 区分。
    return wb_outbound.opener(proxy, fallback_urllib=True)


def _open_url(req, timeout, proxy=""):
    """按账号代理打开请求；proxy 为空时沿用原来的 urlopen 直连语义。

    空串故意不换成 ProxyHandler({}) 的 opener：旧行为里 urlopen 会尊重环境
    代理（与其它未绑定槽的出口一致）；只有绑定了 proxy_slot 的账号才强制
    走 acct.proxy。登录流程没有 acct，仍走 _login_request_json 的直连。
    """
    proxy = str(proxy or "").strip()
    if not proxy:
        return urllib.request.urlopen(req, timeout=timeout)
    return _opener(proxy).open(req, timeout=timeout)


def _api_call(path, access_token, method="GET", body=None, timeout=20.0, proxy=""):
    """调 platform.quwork.cn 的账号接口，返回解包后的 data。"""
    url = _configured("ACCOUNT_BASE", _DEFAULT_ACCOUNT_BASE).rstrip("/") + path
    payload = None
    headers = _web_headers(access_token, json_body=(body is not None))
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with _open_url(req, timeout, proxy=proxy) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        message = _http_error_text(exc)
        if exc.code == 401:
            raise QuWorkAuthError("QuWork 登录态已过期：%s" % message)
        if exc.code == 404:
            raise QuWorkNotFound("QuWork 接口不存在：%s" % message)
        raise QuWorkUpstreamError(
            "QuWork 账号接口 HTTP %d: %s" % (exc.code, message), status=exc.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            OSError) as exc:
        raise QuWorkUnavailable("连不上 QuWork 账号接口：%s" % (exc,))
    try:
        parsed = json.loads(text)
    except Exception:
        raise QuWorkUpstreamError("QuWork 账号接口返回了非 JSON")
    if isinstance(parsed, dict) and parsed.get("success") is False:
        raise QuWorkError(str(parsed.get("message") or "QuWork 账号接口返回失败")[:300])
    if isinstance(parsed, dict) and "data" in parsed:
        return parsed.get("data")
    return parsed


def fetch_self(access_token, timeout=20.0, proxy=""):
    data = _api_call(SELF_PATH, access_token, timeout=timeout, proxy=proxy)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork /api/user/self 返回的结构不是对象")
    return data


def fetch_latest_token(access_token, timeout=20.0, proxy=""):
    data = _api_call(LATEST_TOKEN_PATH, access_token, timeout=timeout, proxy=proxy)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork latest-token 返回的结构不是对象")
    key = str(data.get("key") or "").strip()
    if not key:
        raise QuWorkError("QuWork latest-token 没有返回 key")
    return key if key.startswith("sk-") else "sk-" + key


def fetch_usage_log(access_token, params=None, timeout=20.0, proxy=""):
    """读取 QuWork 平台的积分使用明细（/api/log/self/usage）。

    平台前端把它叫「使用明细」，但每条记录同时覆盖充值、消费、退款等
    积分变动，正是积分明细的数据源。参数由调用方归一后传入。
    """
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    data = _api_call(USAGE_LOG_PATH + query, access_token, timeout=timeout,
                     proxy=proxy)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork 使用明细返回的结构不是对象")
    return data


def refresh_access_token(access_token, timeout=20.0, proxy=""):
    data = _api_call(REFRESH_PATH, access_token, timeout=timeout, proxy=proxy)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork refresh 返回的结构不是对象")
    token = str(data.get("token") or data.get("access_token") or "").strip()
    if not token:
        raise QuWorkAuthError("QuWork 登录态续期没有返回 token")
    return token, _expiry_ms(data.get("expire") or data.get("expiresAt"), token), data
