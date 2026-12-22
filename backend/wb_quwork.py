# -*- coding: utf-8 -*-
"""QuWork（QuWork Chat 网页版）第五出口 —— realm="quwork"。

凭据来自网页登录态，不依赖 QuWork 桌面客户端：
  https://quwork.cn/chat/ 的 localStorage['quwork-chat-auth'] 里存着
  {version: 2, session: {accessToken, expiresAt, llmToken, user}}。

  - accessToken（JWT）调 https://platform.quwork.cn：
      /api/user/self          -> 用户与 points_entitlement（余额）
      /api/user/latest-token  -> {key: "sk-..."} 模型凭证
      /api/user/refresh       -> 续期 accessToken
  - llmToken（sk-...）调 https://llm.quwork.cn：
      /v1/chat/completions    -> OpenAI 兼容 SSE（本模块把请求原样送过去）
      网页版自己走 /v1/messages，但同一个网关也暴露了 chat/completions。
  - 每日签到仍按 dsh-connect-quwork 的实测接口：
      https://llm.rrzu.com/api/user/daily-reward/{status,claim}
      （失败换 https://qurwork-llm.rrzu.com）。

全部只用 Python 3.9 标准库。出口默认关闭。
"""

import base64
import copy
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

REALM = "quwork"
NAME = "QuWork"
DEFAULT_MODEL = "deepseek-flash"
CHAT_PATH = "/v1/chat/completions"
MODELS_PATH = "/v1/models"

ACCOUNT_BASE = os.environ.get("WB_QUWORK_ACCOUNT_BASE") or "https://platform.quwork.cn"
LLM_BASE = os.environ.get("WB_QUWORK_LLM_BASE") or "https://llm.quwork.cn"
DAILY_BASE = os.environ.get("WB_QUWORK_DAILY_BASE") or "https://llm.rrzu.com"
DAILY_FALLBACK_BASE = (os.environ.get("WB_QUWORK_DAILY_FALLBACK_BASE")
                       or "https://qurwork-llm.rrzu.com")

SELF_PATH = "/api/user/self"
LATEST_TOKEN_PATH = "/api/user/latest-token"
REFRESH_PATH = "/api/user/refresh"
REWARD_STATUS_PATH = "/api/user/daily-reward/status"
REWARD_CLAIM_PATH = "/api/user/daily-reward/claim"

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

WEB_VERSION = "1.0"
WEB_ENV = "prod"
# quwork 的 istio 网关对没有浏览器 UA 的请求直接回 405 HTML；这不是鉴权失败，
# 所以所有账号 API 与模型网关请求都必须带一个浏览器 UA。
WEB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0"
)
MAX_TOKEN_LENGTH = 8192
REFRESH_WINDOW_SECONDS = 3600.0
FALLBACK_TOKEN_TTL_MS = 2 * 3600 * 1000
CHECKIN_SLACK_SECONDS = 90.0
CHECKIN_FALLBACK_SECONDS = 6 * 3600
CHECKIN_MIN_SECONDS = 60.0

# 与 dsh-connect-quwork lib/host.js 的 MODELS 一致（2026-12-03 @0cfdc1e）。
MODEL_SPECS = (
    {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash", "contextWindow": 1000000,
     "maxTokens": 384000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "deepseek-v4-pro", "name": "DeepSeek-V4-Pro", "contextWindow": 1000000,
     "maxTokens": 384000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "deepseek-v4-flash", "name": "DeepSeek-V4-Flash", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "glm-5.3-flash", "name": "GLM-5.3-Flash", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "glm-5.2", "name": "GLM-5.2", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "kimi-k2.7-code", "name": "Kimi-K2.7-Code", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"]},
    {"id": "kimi-k3", "name": "Kimi-K3", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"]},
    {"id": "qwen3.8-max", "name": "Qwen3.8-Max", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "qwen3.8-flash", "name": "Qwen3.8-Flash", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "qwen3.7-plus", "name": "Qwen3.7-Plus", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "MiniMax-M2.5", "name": "MiniMax-M2.5", "contextWindow": 1000000,
     "maxTokens": 32768, "input": ["text"]},
    {"id": "Doubao-Seed-2.0-Code", "name": "Doubao-Seed-2.0-Code", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"]},
)
MODEL_IDS = tuple(m["id"] for m in MODEL_SPECS)
_MODEL_BY_LOWER = {m["id"].lower(): m for m in MODEL_SPECS}

DEFAULTS = {
    "enabled": False,
    "timeout_seconds": 30.0,
    "stream_timeout_seconds": 600.0,
    "max_concurrent": 2,
    "busy_wait_seconds": 10.0,
    "model_unusable_ttl_seconds": 1800.0,
    "soft_cooldown_seconds": 60.0,
    "err_cooldown_seconds": 600.0,
    "err_threshold": 3,
    "credits_auto_claim": True,
    "credits_auto_refresh": True,
}

_LOCK = threading.RLock()
_POOLS = {}
_POOLS_LOCK = threading.RLock()
_WECHAT_LOGINS = {}
_WECHAT_LOGINS_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------

class QuWorkError(Exception):
    """所有 QuWork 出口异常的基类。"""


class QuWorkBadRequest(QuWorkError):
    pass


class QuWorkAuthError(QuWorkError):
    pass


class QuWorkUnavailable(QuWorkError):
    pass


class QuWorkBusy(QuWorkUnavailable):
    pass


class QuWorkNotFound(QuWorkError):
    pass


class QuWorkConflict(QuWorkError):
    pass


class QuWorkUpstreamError(QuWorkError):
    def __init__(self, message, status=502, code=""):
        super().__init__(message)
        self.status = status
        self.code = code


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _positive_float(value, default, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float(default)
    if number != number:  # NaN
        number = float(default)
    return max(float(low), min(float(high), number))


def _positive_int(value, default, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(int(low), min(int(high), number))


def _beijing_today(now=None):
    stamp = time.time() if now is None else float(now)
    return time.strftime("%Y-%m-%d", time.gmtime(stamp + 8 * 3600))


def _strip_bearer(raw):
    text = str(raw or "").strip()
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    return text


def _first_text(mapping, keys):
    if not isinstance(mapping, dict):
        return ""
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, bool) or value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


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


def _token_fingerprint(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()[:16]


def _mask_token(token):
    text = str(token or "")
    if len(text) <= 10:
        return ("*" * len(text)) if text else ""
    return text[:4] + "…" + text[-4:]


def _atomic_write(path, payload):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), secrets.token_hex(4))
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def _normalize_config(raw, accounts_dir):
    raw = raw if isinstance(raw, dict) else {}
    return {
        "enabled": raw.get("enabled") is True,
        "timeout_seconds": _positive_float(
            raw.get("timeout_seconds"), DEFAULTS["timeout_seconds"], 1.0, 600.0),
        "stream_timeout_seconds": _positive_float(
            raw.get("stream_timeout_seconds"),
            DEFAULTS["stream_timeout_seconds"], 1.0, 3600.0),
        "max_concurrent": _positive_int(
            raw.get("max_concurrent"), DEFAULTS["max_concurrent"], 1, 50),
        "busy_wait_seconds": _positive_float(
            raw.get("busy_wait_seconds"), DEFAULTS["busy_wait_seconds"], 0.0, 120.0),
        "model_unusable_ttl_seconds": _positive_float(
            raw.get("model_unusable_ttl_seconds"),
            DEFAULTS["model_unusable_ttl_seconds"], 0.0, 86400.0),
        "soft_cooldown_seconds": _positive_float(
            raw.get("soft_cooldown_seconds"),
            DEFAULTS["soft_cooldown_seconds"], 0.0, 3600.0),
        "err_cooldown_seconds": _positive_float(
            raw.get("err_cooldown_seconds"),
            DEFAULTS["err_cooldown_seconds"], 0.0, 86400.0),
        "err_threshold": _positive_int(
            raw.get("err_threshold"), DEFAULTS["err_threshold"], 1, 100),
        "credits_auto_claim": raw.get("credits_auto_claim", True) is not False,
        "credits_auto_refresh": raw.get("credits_auto_refresh", True) is not False,
        "accounts_dir": accounts_dir,
    }


def load_config(accounts_dir):
    import wb_settings
    raw = (wb_settings.load(accounts_dir) or {}).get("quwork")
    return _normalize_config(raw, accounts_dir)


def save_config(accounts_dir, patch):
    if not isinstance(patch, dict):
        raise ValueError("quwork settings must be an object")
    import wb_settings
    with _LOCK:
        current = load_config(accounts_dir)
        merged = dict(current)
        for key in DEFAULTS:
            if key in patch:
                merged[key] = patch[key]
        cleaned = _normalize_config(merged, accounts_dir)
        data = wb_settings.load(accounts_dir)
        data["quwork"] = {k: cleaned[k] for k in DEFAULTS}
        wb_settings.save(accounts_dir, data)
        return load_config(accounts_dir)


def configured(accounts_dir):
    return bool(load_config(accounts_dir).get("enabled"))


def configured_config(config):
    return bool(config and config.get("enabled"))


def accounts_path(accounts_dir):
    return os.path.join(accounts_dir, "quwork")


def masked_config(accounts_dir):
    cfg = load_config(accounts_dir)
    pool = pool_for(accounts_dir, trigger_auto=False)
    out = {k: v for k, v in cfg.items() if k != "accounts_dir"}
    out["configured"] = bool(cfg["enabled"])
    out["accounts"] = len(pool.accounts) if pool else 0
    out["healthy"] = pool.stats().get("healthy", 0) if pool else 0
    return out


# ---------------------------------------------------------------------------
# 账号文件
# ---------------------------------------------------------------------------

def _safe_uid_filename(uid):
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(uid or "").strip()).strip("._")
    return "quwork-%s.json" % (safe or "unknown")


def _sanitize_auth_doc(data):
    """把各种导入形状归一成账号文件；失败返回 None。"""
    if not isinstance(data, dict):
        return None
    sess = data.get("session") if isinstance(data.get("session"), dict) else data
    access = _strip_bearer(_first_text(
        sess, ("accessToken", "access_token", "access", "token")))
    llm = _strip_bearer(_first_text(
        sess, ("llmToken", "llm_token", "model_key", "modelKey")))
    if not access:
        return None
    if len(access) > MAX_TOKEN_LENGTH or len(llm) > MAX_TOKEN_LENGTH:
        return None
    user = sess.get("user") if isinstance(sess.get("user"), dict) else {}
    uid = _first_text(sess, ("uid", "user_id", "userId", "id")) or \
        _first_text(user, ("id", "uid", "user_id", "userId")) or _jwt_uid(access)
    if not uid:
        uid = "qw-" + _token_fingerprint(access)
    doc = dict(data)
    doc.pop("session", None)
    doc["uid"] = str(uid)
    doc["access_token"] = access
    doc["llm_token"] = llm
    doc["expires_at"] = _expiry_ms(
        sess.get("expiresAt") or sess.get("expires_at") or sess.get("expire"), access)
    doc["nickname"] = (_first_text(sess, ("nickname", "name", "displayName"))
                       or _first_text(user, ("displayName", "nickname", "username", "name"))
                       or str(uid))
    doc["username"] = _first_text(user, ("username", "name")) or doc["nickname"]
    doc["email"] = _first_text(user, ("email",)) or _first_text(sess, ("email",))
    doc["phone"] = _first_text(user, ("phone",)) or _first_text(sess, ("phone",))
    doc["user"] = {k: user[k] for k in
                   ("id", "username", "displayName", "avatarUrl", "phone") if k in user}
    # 丢弃从浏览器复制的无关字段，避免账号文件越写越大。
    for key in ("version", "createdAt", "updatedAt", "accessToken", "llmToken",
                "expiresAt", "expire", "access", "token", "model_key", "modelKey",
                "user_id", "userId", "assigned_at", "created_at"):
        doc.pop(key, None)
    return doc


def load_auths(accounts_dir):
    folder = accounts_path(accounts_dir)
    out = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    seen = set()
    for name in names:
        if not name.endswith(".json") or name == "state.json" or ".tmp." in name:
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            continue
        doc = _sanitize_auth_doc(raw)
        if not doc:
            continue
        if doc["uid"] in seen:
            continue
        seen.add(doc["uid"])
        doc["_path"] = path
        out.append(doc)
    return out


def save_auth(accounts_dir, auth):
    doc = _sanitize_auth_doc(auth)
    if doc is None:
        doc = dict(auth)
    uid = doc.get("uid") or "unknown"
    target = os.path.join(accounts_path(accounts_dir), _safe_uid_filename(uid))
    old_path = auth.get("_path")
    doc.pop("_path", None)
    _atomic_write(target, doc)
    if old_path and os.path.abspath(old_path) != os.path.abspath(target):
        try:
            os.remove(old_path)
        except OSError:
            pass
    doc["_path"] = target
    return doc


def delete_auth(accounts_dir, uid, path=None):
    removed = False
    for candidate in (path, os.path.join(accounts_path(accounts_dir),
                                           _safe_uid_filename(uid))):
        if not candidate:
            continue
        try:
            os.remove(candidate)
            removed = True
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return removed


# ---------------------------------------------------------------------------
# 上游 HTTP
# ---------------------------------------------------------------------------

def _web_headers(token, json_body=False, accept="application/json"):
    headers = {
        "Accept": accept,
        "Authorization": "Bearer " + str(token or ""),
        "User-Agent": WEB_USER_AGENT,
        "X-QuWork-Chat-Env": WEB_ENV,
        "X-QuWork-Chat-Version": WEB_VERSION,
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


def _api_call(path, access_token, method="GET", body=None, timeout=20.0):
    """调 platform.quwork.cn 的账号接口，返回解包后的 data。"""
    url = ACCOUNT_BASE.rstrip("/") + path
    payload = None
    headers = _web_headers(access_token, json_body=(body is not None))
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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


def fetch_self(access_token, timeout=20.0):
    data = _api_call(SELF_PATH, access_token, timeout=timeout)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork /api/user/self 返回的结构不是对象")
    return data


def fetch_latest_token(access_token, timeout=20.0):
    data = _api_call(LATEST_TOKEN_PATH, access_token, timeout=timeout)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork latest-token 返回的结构不是对象")
    key = str(data.get("key") or "").strip()
    if not key:
        raise QuWorkError("QuWork latest-token 没有返回 key")
    return key if key.startswith("sk-") else "sk-" + key


def refresh_access_token(access_token, timeout=20.0):
    data = _api_call(REFRESH_PATH, access_token, timeout=timeout)
    if not isinstance(data, dict):
        raise QuWorkError("QuWork refresh 返回的结构不是对象")
    token = str(data.get("token") or data.get("access_token") or "").strip()
    if not token:
        raise QuWorkAuthError("QuWork 登录态续期没有返回 token")
    return token, _expiry_ms(data.get("expire") or data.get("expiresAt"), token), data


def _point_value(ent, key):
    for name in (key, key.replace("_", "")):
        value = ent.get(name) if isinstance(ent, dict) else None
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def parse_credit(user_data):
    """从 /api/user/self 的 data 里提取积分，返回 (数值 or None, 明细 dict)。"""
    if not isinstance(user_data, dict):
        return None, {}
    ent = (user_data.get("points_entitlement")
           or user_data.get("pointsEntitlement") or {})
    if not isinstance(ent, dict):
        ent = {}
    total = _point_value(ent, "total_points")
    if total is None:
        total = _point_value(ent, "totalPoints")
    if total is None:
        for key in ("amount", "points", "credit"):
            try:
                if user_data.get(key) not in (None, ""):
                    total = float(user_data.get(key))
                    break
            except (TypeError, ValueError):
                continue
    detail = {
        "remain": total,
        "total": total,
        "limited": _point_value(ent, "limited_points"),
        "permanent": _point_value(ent, "permanent_points"),
        "active_subscription": ent.get("active_subscription")
        or ent.get("activeSubscription"),
        "unit": "积分",
    }
    return total, detail


# ---------------------------------------------------------------------------
# 账号
# ---------------------------------------------------------------------------

class QuWorkAccount(object):
    realm = REALM
    product = REALM
    chat_path = CHAT_PATH

    def __init__(self, auth, pool):
        self.auth = dict(auth)
        self.pool = pool
        self.uid = str(auth.get("uid") or "")
        self.name = self.uid
        self.nickname = str(auth.get("nickname") or self.uid)
        self.username = str(auth.get("username") or "")
        self.email = str(auth.get("email") or "")
        self.phone = str(auth.get("phone") or "")
        self.proxy_slot = str(auth.get("proxy_slot") or "").strip()
        self.proxy = ""
        self.disabled = False
        self.disabled_reason = ""
        self.manual_disabled = False
        self.needs_relogin = False
        self.err_count = 0
        self.auth_err_count = 0
        self.cool_until = 0.0
        self.last_error = ""
        self.last_used = 0.0
        self.active_concurrent = 0
        self.max_concurrent = int(pool.config.get("max_concurrent", 2) or 2)
        self.model_cool_until = {}
        self.model_unusable = {}
        self.models = list(MODEL_IDS)
        self.note = ""
        self.group = ""
        self.weight = 1
        self.reserve_credits = None
        self.disabled_models = []
        self.tasks_enabled = True
        self.checkin = None
        self.next_checkin_at = 0.0
        self._lock = threading.RLock()
        self._refresh_lock = threading.RLock()

    # ---- 基础属性 ----
    def chat_base_url(self):
        return LLM_BASE

    def access_token(self):
        with self._lock:
            return _strip_bearer(self.auth.get("access_token") or "")

    def llm_token(self):
        with self._lock:
            return _strip_bearer(self.auth.get("llm_token") or "")

    def expires_at(self):
        with self._lock:
            ms = int(self.auth.get("expires_at") or 0)
        if not ms:
            ms = _jwt_expiry_ms(self.access_token())
        return ms / 1000.0 if ms > 0 else 0.0

    def token_remaining(self):
        exp = self.expires_at()
        return max(0.0, exp - time.time()) if exp else 0.0

    def expired(self):
        exp = self.expires_at()
        return bool(exp and exp <= time.time())

    def expiring_soon(self, skew=REFRESH_WINDOW_SECONDS):
        exp = self.expires_at()
        return bool(exp and (exp - time.time()) <= float(skew))

    def healthy(self, now=None):
        now = time.time() if now is None else now
        return ((not self.disabled) and (not self.needs_relogin) and now >= self.cool_until)

    def available_credits(self):
        with self._lock:
            raw = self.auth.get("credit")
        if raw is None or isinstance(raw, bool):
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    def consume_credit(self, amount):
        try:
            number = float(amount or 0)
        except (TypeError, ValueError):
            return
        if number <= 0:
            return
        with self._lock:
            cur = self.auth.get("credit")
            if cur is None:
                return
            try:
                self.auth["credit"] = max(0.0, round(float(cur) - number, 4))
            except (TypeError, ValueError):
                return
            self.auth["credit_at"] = time.time()

    def checked_in_today(self, now=None):
        today = _beijing_today(now)
        if str(self.auth.get("checked_in") or "") == today:
            return True
        entry = self.checkin if isinstance(self.checkin, dict) else {}
        return bool(entry.get("ok")
                    and str(entry.get("checked_at") or "").startswith(today))

    def has_model(self, model):
        if not model:
            return True
        return str(model).strip().lower() in _MODEL_BY_LOWER

    def model_usable(self, model, now=None):
        mid = str(model or "").strip().lower()
        if not mid:
            return True
        now = time.time() if now is None else now
        with self._lock:
            if mid in self.disabled_models:
                return False
            until = self.model_cool_until.get(mid)
            if until is not None:
                if now < float(until):
                    return False
                self.model_cool_until.pop(mid, None)
        entry = self.model_unusable.get(mid)
        if not entry:
            return True
        ttl = float(self.pool.config.get("model_unusable_ttl_seconds", 1800.0))
        return (now - float(entry[1])) >= ttl

    def set_model_cooldown(self, model, delay, now=None):
        mid = str(model or "").strip().lower()
        if not mid or delay <= 0:
            return
        now = time.time() if now is None else float(now)
        with self._lock:
            self.model_cool_until[mid] = max(
                float(self.model_cool_until.get(mid, 0.0)), now + float(delay))

    def clear_model_cooldown(self, model=None):
        with self._lock:
            if model:
                self.model_cool_until.pop(str(model).strip().lower(), None)
            else:
                self.model_cool_until.clear()

    def mark_model_unusable(self, model, reason):
        if model:
            self.model_unusable[str(model).strip().lower()] = (
                str(reason or "")[:160], time.time())

    def mark_model_usable(self, model):
        if model:
            self.model_unusable.pop(str(model).strip().lower(), None)

    def record_request(self, now=None):
        # 兼容通用出口的调用；本模块只保留 last_used。
        self.last_used = time.time() if now is None else float(now)

    def view(self):
        now = time.time()
        cooling = (not self.disabled) and now < self.cool_until
        with self._lock:
            auth = dict(self.auth)
        exp = self.expires_at()
        return {
            "name": self.uid,
            "uid": self.uid,
            "nickname": self.nickname,
            "username": self.username,
            "email": self.email,
            "phone": self.phone,
            "credits": ({"remain": self.available_credits(),
                         "unit": "积分"}
                        if self.available_credits() is not None else None),
            "checkin": self.checkin,
            "next_checkin_at": self.next_checkin_at or None,
            "disabled": self.disabled,
            "manual_disabled": bool(self.manual_disabled),
            "needs_relogin": bool(self.needs_relogin),
            "cooling": cooling,
            "until": (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.cool_until))
                      if cooling else ""),
            "err_count": self.err_count,
            "reason": self.disabled_reason or self.last_error,
            "last_error": self.last_error,
            "active_concurrent": self.active_concurrent,
            "max_concurrent": self.max_concurrent,
            "token_remaining": int(self.token_remaining()) if exp else 0,
            "expires_at": (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(exp))
                           if exp else ""),
            "models": len(self.models),
            "note": self.note,
            "group": self.group,
            "weight": int(self.weight or 1),
            "reserve_credits": self.reserve_credits,
            "disabled_models": list(self.disabled_models),
            "tasks_enabled": bool(self.tasks_enabled),
            "access_token": _mask_token(auth.get("access_token") or ""),
            "llm_token": _mask_token(auth.get("llm_token") or ""),
            "credit_at": auth.get("credit_at"),
        }

    def update_auth(self, **fields):
        with self._lock:
            for key, value in fields.items():
                self.auth[key] = value
            self.auth = save_auth(self.pool.accounts_dir, self.auth)


class QuWorkPool(object):
    def __init__(self, accounts_dir, config):
        self.accounts_dir = accounts_dir
        self.folder = accounts_path(accounts_dir)
        self.state_file = os.path.join(self.folder, "state.json")
        self.config = dict(config)
        self.accounts = []
        self._lock = threading.RLock()
        self._release_cond = threading.Condition()
        self._affinity = {}
        self.load()

    def load(self):
        auths = load_auths(self.accounts_dir)
        state = self._load_state()
        accounts = []
        for auth in auths:
            acct = QuWorkAccount(auth, self)
            entry = state.get(acct.uid) or {}
            acct.err_count = int(entry.get("err_count") or 0)
            acct.cool_until = float(entry.get("cool_until") or 0)
            acct.disabled = bool(entry.get("disabled"))
            acct.disabled_reason = str(entry.get("reason") or "")
            acct.last_error = str(entry.get("last_error") or "")
            acct.manual_disabled = entry.get("manual_disabled") is True
            acct.needs_relogin = bool(entry.get("needs_relogin"))
            acct.auth_err_count = int(entry.get("auth_err_count") or 0)
            acct.note = str(entry.get("note") or "")[:200]
            acct.group = str(entry.get("group") or "").strip()[:40]
            try:
                acct.weight = max(1, min(100, int(entry.get("weight") or 1)))
            except (TypeError, ValueError):
                acct.weight = 1
            rc = entry.get("reserve_credits")
            if rc not in (None, ""):
                try:
                    acct.reserve_credits = max(0.0, float(rc))
                except (TypeError, ValueError):
                    acct.reserve_credits = None
            raw_dm = entry.get("disabled_models")
            acct.disabled_models = sorted(
                {str(m).strip().lower() for m in raw_dm if str(m).strip()}
            ) if isinstance(raw_dm, list) else []
            acct.tasks_enabled = bool(entry.get("tasks_enabled", True))
            if isinstance(entry.get("checkin"), dict):
                acct.checkin = entry["checkin"]
            try:
                acct.next_checkin_at = float(entry.get("next_checkin_at") or 0)
            except (TypeError, ValueError):
                acct.next_checkin_at = 0.0
            accounts.append(acct)
        with self._lock:
            self.accounts = accounts
            for acct in accounts:
                acct.max_concurrent = int(self.config.get("max_concurrent", 2) or 2)

    def _load_state(self):
        try:
            with open(self.state_file, encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return {}
        if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
            return raw["accounts"]
        return {}

    def save_state(self):
        with self._lock:
            accounts = list(self.accounts)
        data = {}
        for acct in accounts:
            data[acct.uid] = {
                "err_count": acct.err_count,
                "cool_until": acct.cool_until,
                "disabled": acct.disabled,
                "manual_disabled": bool(acct.manual_disabled),
                "needs_relogin": bool(acct.needs_relogin),
                "auth_err_count": acct.auth_err_count,
                "reason": acct.disabled_reason,
                "last_error": acct.last_error,
                "checkin": acct.checkin,
                "next_checkin_at": acct.next_checkin_at,
                "note": acct.note,
                "group": acct.group,
                "weight": int(acct.weight or 1),
                "reserve_credits": acct.reserve_credits,
                "disabled_models": list(acct.disabled_models),
                "tasks_enabled": bool(acct.tasks_enabled),
            }
        try:
            _atomic_write(self.state_file, {"accounts": data})
        except Exception:
            pass

    def get(self, uid):
        with self._lock:
            for acct in self.accounts:
                if acct.uid == uid or acct.name == uid:
                    return acct
        return None

    def list(self):
        with self._lock:
            accounts = list(self.accounts)
        return [acct.view() for acct in sorted(accounts, key=lambda a: a.uid)]

    def stats(self):
        now = time.time()
        total = healthy = disabled = cooling = relogin = 0
        with self._lock:
            accounts = list(self.accounts)
        for acct in accounts:
            total += 1
            if acct.disabled:
                disabled += 1
            elif acct.needs_relogin:
                relogin += 1
            elif now < acct.cool_until:
                cooling += 1
            else:
                healthy += 1
        return {"total": total, "healthy": healthy, "disabled": disabled,
                "cooling": cooling, "needs_relogin": relogin}

    def add(self, auth):
        doc = _sanitize_auth_doc(auth)
        if doc is None:
            raise QuWorkBadRequest("凭证缺少 access_token")
        with self._lock:
            existing = self.get(doc["uid"])
            if existing is not None:
                merged = dict(existing.auth)
                merged.pop("_path", None)
                for key, value in doc.items():
                    if key != "_path":
                        merged[key] = value
                saved = save_auth(self.accounts_dir, merged)
                existing.auth = saved
                existing.nickname = saved.get("nickname") or existing.uid
                existing.needs_relogin = False
                existing.auth_err_count = 0
                if not existing.manual_disabled:
                    existing.disabled = False
                    existing.disabled_reason = ""
                    existing.last_error = ""
                    existing.err_count = 0
                    existing.cool_until = 0.0
                self.save_state()
                return existing
            saved = save_auth(self.accounts_dir, doc)
            acct = QuWorkAccount(saved, self)
            self.accounts.append(acct)
        self.save_state()
        return acct

    def remove(self, uid):
        acct = self.get(uid)
        if acct is None:
            return False
        path = acct.auth.get("_path")
        with self._lock:
            self.accounts = [a for a in self.accounts if a.uid != uid]
        delete_auth(self.accounts_dir, uid, path=path)
        self.save_state()
        return True

    def enable(self, uid):
        acct = self.get(uid)
        if acct is None:
            return False
        acct.disabled = False
        acct.disabled_reason = ""
        acct.manual_disabled = False
        acct.needs_relogin = False
        acct.auth_err_count = 0
        acct.last_error = ""
        acct.err_count = 0
        acct.cool_until = 0.0
        self.save_state()
        return True

    def disable(self, uid, reason="manual disable"):
        acct = self.get(uid)
        if acct is None:
            return False
        acct.disabled = True
        acct.disabled_reason = reason
        acct.manual_disabled = True
        acct.last_error = reason
        self.save_state()
        return True

    def clear_cooldown(self, uid):
        acct = self.get(uid)
        if acct is None:
            return False
        acct.cool_until = 0.0
        acct.err_count = 0
        acct.auth_err_count = 0
        acct.last_error = ""
        acct.clear_model_cooldown()
        self.save_state()
        return True

    def set_note(self, uid, note):
        acct = self.get(uid)
        if acct is None:
            return False
        acct.note = str(note or "").strip()[:200]
        self.save_state()
        return True

    def set_group(self, uid, group):
        acct = self.get(uid)
        if acct is None:
            return False
        acct.group = str(group or "").strip()[:40]
        self.save_state()
        return True

    def set_weight(self, uid, weight):
        acct = self.get(uid)
        if acct is None:
            return False
        if isinstance(weight, bool):
            raise QuWorkBadRequest("weight must be an integer")
        try:
            val = int(weight)
        except (TypeError, ValueError):
            raise QuWorkBadRequest("weight must be an integer")
        acct.weight = max(1, min(100, val))
        self.save_state()
        return True

    def set_reserve_credits(self, uid, value):
        acct = self.get(uid)
        if acct is None:
            return False
        if value is None or str(value).strip() == "":
            acct.reserve_credits = None
        else:
            try:
                num = float(value)
            except (TypeError, ValueError):
                raise QuWorkBadRequest("reserve_credits must be a number")
            if num < 0:
                raise QuWorkBadRequest("reserve_credits cannot be negative")
            acct.reserve_credits = round(num, 2)
        self.save_state()
        return True

    def set_disabled_models(self, uid, models):
        acct = self.get(uid)
        if acct is None:
            return False
        if models is None:
            clean = []
        elif isinstance(models, list):
            clean = sorted({str(m).strip().lower() for m in models if str(m).strip()})
        else:
            raise QuWorkBadRequest("models must be a list")
        acct.disabled_models = clean
        self.save_state()
        return True

    def set_tasks_enabled(self, uid, enabled):
        acct = self.get(uid)
        if acct is None:
            return False
        acct.tasks_enabled = bool(enabled)
        self.save_state()
        return True

    def bind_session(self, session_key, uid):
        if not session_key or not uid:
            return
        with self._lock:
            self._affinity[session_key] = uid
            if len(self._affinity) > 4096:
                for key in list(self._affinity)[:1024]:
                    self._affinity.pop(key, None)

    def pick(self, model="", session_key=None, exclude=None, allowed_accounts=None):
        exclude = set(exclude or ())
        now = time.time()
        with self._lock:
            accounts = list(self.accounts)
            sticky_uid = self._affinity.get(session_key) if session_key else None
        sticky = None
        if sticky_uid and sticky_uid not in exclude and (
                allowed_accounts is None or sticky_uid in allowed_accounts):
            cand = self.get(sticky_uid)
            if (cand and cand.healthy(now) and cand.has_model(model)
                    and cand.model_usable(model, now)
                    and cand.active_concurrent < cand.max_concurrent):
                sticky = cand
        if sticky is not None:
            return sticky
        candidates = [
            a for a in accounts
            if a.uid not in exclude
            and (allowed_accounts is None or a.uid in allowed_accounts)
            and a.healthy(now)
            and a.active_concurrent < a.max_concurrent
            and a.model_usable(model, now)
        ]
        capable = [a for a in candidates if a.has_model(model)]
        pool = capable or candidates
        if not pool:
            return None
        pool.sort(key=lambda a: (
            round(a.active_concurrent / float(max(1, a.max_concurrent)), 4),
            0 if a.available_credits() is None else (1 if a.available_credits() > 0 else 2),
            a.last_used or 0.0,
            a.uid,
        ))
        return pool[0]

    def acquire(self, acct):
        with acct._lock:
            if acct.active_concurrent >= acct.max_concurrent:
                return False
            acct.active_concurrent += 1
            acct.last_used = time.time()
            return True

    def release(self, acct):
        released = False
        with acct._lock:
            if acct.active_concurrent > 0:
                acct.active_concurrent -= 1
                released = True
        if released:
            with self._release_cond:
                self._release_cond.notify_all()

    def wait_for_slot(self, timeout):
        with self._release_cond:
            return self._release_cond.wait(max(0.0, float(timeout)))

    def busy_accounts(self, exclude=None, allowed_accounts=None):
        exclude = set(exclude or ())
        now = time.time()
        with self._lock:
            accounts = list(self.accounts)
        return [a for a in accounts
                if a.uid not in exclude
                and (allowed_accounts is None or a.uid in allowed_accounts)
                and a.healthy(now)
                and a.active_concurrent >= a.max_concurrent]

    def note_success(self, acct, model=""):
        changed = False
        if acct.err_count or acct.cool_until or acct.last_error or acct.auth_err_count:
            acct.err_count = 0
            acct.auth_err_count = 0
            acct.cool_until = 0.0
            acct.last_error = ""
            changed = True
        if model:
            acct.clear_model_cooldown(model)
        if changed:
            self.save_state()

    def note_error(self, acct, message, soft=False, cooldown=None):
        acct.last_error = str(message or "")[:200]
        if soft:
            delay = float(self.config.get("soft_cooldown_seconds", 60.0)
                          if cooldown is None else cooldown)
            if delay > 0:
                acct.cool_until = time.time() + delay
        else:
            acct.err_count += 1
            threshold = int(self.config.get("err_threshold", 3))
            if acct.err_count >= threshold:
                acct.err_count = 0
                delay = float(self.config.get("err_cooldown_seconds", 600.0))
                if delay > 0:
                    acct.cool_until = time.time() + delay
        self.save_state()

    def note_auth_failure(self, acct, message):
        acct.last_error = str(message or "")[:200]
        acct.auth_err_count += 1
        acct.needs_relogin = True
        self.save_state()


def pool_for(accounts_dir, trigger_auto=True):
    key = os.path.abspath(str(accounts_dir or "."))
    cfg = load_config(accounts_dir)
    with _POOLS_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            pool = QuWorkPool(accounts_dir, cfg)
            _POOLS[key] = pool
        else:
            pool.config = cfg
            for acct in pool.accounts:
                acct.max_concurrent = int(cfg.get("max_concurrent", 2) or 2)
    return pool


def invalidate_pool(accounts_dir=None):
    with _POOLS_LOCK:
        if accounts_dir is None:
            _POOLS.clear()
        else:
            _POOLS.pop(os.path.abspath(str(accounts_dir)), None)


# ---------------------------------------------------------------------------
# 账号登录态补全 / 刷新
# ---------------------------------------------------------------------------

def _set_credit(acct, user_data):
    total, detail = parse_credit(user_data)
    with acct._lock:
        if total is not None:
            acct.auth["credit"] = total
        acct.auth["credit_detail"] = detail
        acct.auth["credit_at"] = time.time()
    try:
        acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
    except Exception:
        pass
    return total, detail


def _apply_user_data(acct, user_data):
    """把 /api/user/self 的返回同时写回账号的名称与 uid 线索。"""
    if not isinstance(user_data, dict):
        return
    uid = _first_text(user_data, ("id", "uid", "user_id", "userId"))
    if uid and str(uid) != acct.uid:
        # uid 变化太罕见；不原地改文件名，保留原 uid 以维持状态引用。
        pass
    name = _first_text(user_data,
                       ("displayName", "display_name", "username", "nickname", "name"))
    if name:
        acct.nickname = name
        acct.auth["nickname"] = name
    _set_credit(acct, user_data)


def ensure_access_token(acct, config=None, force=False):
    """必要时用 /api/user/refresh 续期 accessToken。返回可用 token。"""
    cfg = config or acct.pool.config
    with acct._refresh_lock:
        token = acct.access_token()
        if not token:
            raise QuWorkAuthError("QuWork 账号没有 access_token，请重新从网页登录态导入")
        if not force and not acct.expiring_soon():
            return token
        try:
            new_token, expires_at, data = refresh_access_token(
                token, timeout=float(cfg.get("timeout_seconds", 30.0)))
        except QuWorkAuthError:
            acct.needs_relogin = True
            acct.pool.save_state()
            raise
        acct.auth["access_token"] = new_token
        if expires_at:
            acct.auth["expires_at"] = int(expires_at)
        if isinstance(data, dict):
            llm = _first_text(data, ("llm_token", "llmToken"))
            if llm:
                acct.auth["llm_token"] = llm if llm.startswith("sk-") else "sk-" + llm
            user = data.get("user")
            if isinstance(user, dict):
                acct.auth["user"] = user
        acct.auth["updated_at"] = time.time()
        acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
        acct.needs_relogin = False
        return new_token


def ensure_llm_token(acct, config=None, force=False):
    cfg = config or acct.pool.config
    token = acct.llm_token()
    if token and not force:
        return token
    access = ensure_access_token(acct, cfg)
    key = fetch_latest_token(access, timeout=float(cfg.get("timeout_seconds", 30.0)))
    acct.auth["llm_token"] = key
    acct.auth["llm_token_at"] = time.time()
    acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
    return key


def fetch_balance(acct, config=None, timeout=15.0):
    cfg = config or acct.pool.config
    token = ensure_access_token(acct, cfg)
    try:
        data = fetch_self(token, timeout=timeout)
    except QuWorkAuthError:
        token = ensure_access_token(acct, cfg, force=True)
        data = fetch_self(token, timeout=timeout)
    _apply_user_data(acct, data)
    acct.pool.save_state()
    return {"ok": True, "credits": acct.available_credits()}


def _credit_usd(acct, data):
    total, detail = parse_credit(data)
    return total, detail


def refresh_credits(config, uids=None):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    wanted = {str(u) for u in (uids or []) if str(u).strip()}
    out, errors = [], []
    for acct in list(pool.accounts):
        if acct.disabled:
            continue
        if wanted and acct.uid not in wanted:
            continue
        try:
            fetch_balance(acct, config)
            out.append(acct.uid)
        except Exception as exc:
            errors.append({"uid": acct.uid, "error": str(exc)[:200]})
    return {"ok": not errors, "refreshed": out, "errors": errors}


def credit_detail(config, uid):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    acct = pool.get(uid)
    if acct is None:
        raise QuWorkNotFound("QuWork 账号不存在")
    detail = acct.auth.get("credit_detail") or {}
    return {"ok": True, "uid": acct.uid, "credits": acct.available_credits(),
            "detail": detail, "credit_at": acct.auth.get("credit_at")}


# ---------------------------------------------------------------------------
# 每日签到
# ---------------------------------------------------------------------------

def _daily_call(path, token, method="GET", timeout=20.0):
    """daily-reward 接口走桌面插件验证过的两个域名，依次试。"""
    last = None
    for base in (DAILY_BASE, DAILY_FALLBACK_BASE):
        url = base.rstrip("/") + path
        headers = _web_headers(token, json_body=False)
        req = urllib.request.Request(url, headers=headers, method=method)
        if method == "POST":
            req.add_header("Content-Type", "application/json")
            req.data = b"{}"
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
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


def checkin_account(acct, config=None, timeout=20.0):
    """查 status；可领就 claim。更新账号状态并返回摘要。"""
    cfg = config or acct.pool.config
    token = ensure_access_token(acct, cfg)
    try:
        status = _daily_call(REWARD_STATUS_PATH, token, timeout=timeout)
    except QuWorkAuthError:
        token = ensure_access_token(acct, cfg, force=True)
        status = _daily_call(REWARD_STATUS_PATH, token, timeout=timeout)
    next_refresh = status.get("next_refresh_at") or 0
    consecutive = status.get("consecutive_days") or 0
    can_claim = status.get("can_claim") is True
    claimed = status.get("claimed") is True
    result = {
        "uid": acct.uid, "ok": False, "status": "unknown", "checked_at": "",
        "consecutive_days": consecutive, "next_refresh_at": next_refresh,
        "next_checkin_at": 0.0, "message": "",
    }
    if can_claim and cfg.get("credits_auto_claim", True):
        try:
            claim = _daily_call(REWARD_CLAIM_PATH, token, method="POST", timeout=timeout)
        except QuWorkError as exc:
            result.update(status="claim_failed", message=str(exc)[:200])
            acct.checkin = dict(result)
            acct.pool.save_state()
            return result
        points = claim.get("points") or 0
        result.update(
            ok=True, status="claimed", points=points,
            consecutive_days=claim.get("consecutive_days") or consecutive,
            next_checkin_at=time.time() + _checkin_delay(next_refresh),
            message="签到成功 +%s 积分" % points,
        )
        acct.auth["checked_in"] = _beijing_today()
    elif can_claim:
        result.update(status="claimable", message="今日可领，未自动领取")
    elif claimed:
        result.update(ok=True, status="already_claimed", message="今日已签到",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
        acct.auth["checked_in"] = _beijing_today()
    elif status.get("wechat_required"):
        result.update(status="wechat_required",
                      message="需先绑定微信后才能领取每日积分",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
    else:
        result.update(status="not_claimable", message="服务端说现在不可领",
                      next_checkin_at=time.time() + _checkin_delay(next_refresh))
    result["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    acct.checkin = dict(result)
    acct.next_checkin_at = float(result.get("next_checkin_at") or 0)
    acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
    acct.pool.save_state()
    return result


def checkin(config, uid="", uids=None):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    wanted = set()
    if uid:
        wanted.add(str(uid))
    for item in (uids or []):
        if str(item).strip():
            wanted.add(str(item))
    out = []
    for acct in list(pool.accounts):
        if wanted and acct.uid not in wanted:
            continue
        try:
            res = checkin_account(acct, config=config)
        except Exception as exc:
            res = {"uid": acct.uid, "ok": False, "status": "error",
                   "message": str(exc)[:200]}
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
    checked = 0
    for acct in list(pool.accounts):
        if acct.disabled or not acct.tasks_enabled:
            continue
        if acct.checked_in_today() and not acct.next_checkin_at:
            continue
        if acct.next_checkin_at and now < acct.next_checkin_at:
            continue
        try:
            res = checkin_account(acct, config=cfg)
            if res.get("ok"):
                checked += 1
        except Exception:
            try:
                acct.next_checkin_at = now + CHECKIN_FALLBACK_SECONDS
                acct.pool.save_state()
            except Exception:
                pass
    return checked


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


# ---------------------------------------------------------------------------
# 模型目录
# ---------------------------------------------------------------------------

def _format_model_entry(spec, now=None):
    now = int(time.time()) if now is None else int(now)
    inputs = list(spec.get("input") or ["text"])
    vision = "image" in inputs
    efforts = list(spec.get("reasoningEfforts") or [])
    entry = {
        "id": spec["id"],
        "object": "model",
        "created": now,
        "owned_by": REALM,
        "provider": REALM,
        "name": spec.get("name") or spec["id"],
        "visible": True,
        "capabilities": {"vision": vision, "tool_calls": True,
                         "reasoning": bool(efforts)},
        "supports_vision": vision,
        "supports_images": vision,
        "supports_reasoning": bool(efforts),
        "supports_tool_calls": True,
        "vision": vision,
        "multimodal": vision,
        "abilities": {"vision": vision, "functionCall": True,
                      "function_call": True, "reasoning": bool(efforts)},
        "input_modalities": inputs,
        "output_modalities": ["text"],
        "modalities": {"input": inputs, "output": ["text"]},
        "architecture": {"input_modalities": inputs,
                         "output_modalities": ["text"],
                         "modality": "+".join(inputs) + "->text"},
        "context_window": int(spec.get("contextWindow") or 0),
        "context_length": int(spec.get("contextWindow") or 0),
        "max_input_tokens": int(spec.get("contextWindow") or 0),
        "max_tokens": int(spec.get("maxTokens") or 0),
        "max_output_tokens": int(spec.get("maxTokens") or 0),
        "max_completion_tokens": int(spec.get("maxTokens") or 0),
        "max_output": int(spec.get("maxTokens") or 0),
    }
    if efforts:
        entry["reasoning_efforts"] = efforts
        entry["reasoning_can_disable"] = "off" in efforts
    return entry


def model_entries(config):
    now = int(time.time())
    return [_format_model_entry(spec, now) for spec in MODEL_SPECS]


def models_meta(config):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    return {
        "source": "quwork",
        "fetched_at": int(time.time()),
        "stale": False,
        "accounts": len(pool.accounts),
    }


def invalidate_models():
    return None


def invalidate_overview():
    return None


def refresh_models(config):
    return {"ok": True, "count": len(MODEL_IDS)}


# ---------------------------------------------------------------------------
# Chat：请求体、思考开关、SSE 包装
# ---------------------------------------------------------------------------

def _thinking_fields(model_id, effort):
    """dsh-connect-quwork 实测的思考开关写法。"""
    mid = str(model_id or "").lower()
    if mid.startswith("deepseek"):
        fam = "deepseek"
    elif mid.startswith("glm"):
        fam = "glm"
    elif mid.startswith("qwen"):
        fam = "qwen"
    else:
        return {}
    e = str(effort or "").strip().lower()
    if e in ("off", "none", "disabled"):
        return {"thinking": {"type": "disabled"}}
    if e in ("", "auto", "default"):
        return {}
    out = {"thinking": {"type": "enabled"}}
    if fam in ("deepseek", "qwen"):
        wire = {"low": "low", "high": "high", "max": "max", "xhigh": "high"}.get(e)
        if wire:
            out["reasoning_effort"] = wire
    return out


def build_chat_body(payload, config=None):
    """把 hub 的 OpenAI chat 请求变成送 QuWork 网关的 body。"""
    body = dict(payload or {})
    body["stream"] = True
    if not str(body.get("model") or "").strip():
        body["model"] = DEFAULT_MODEL
    for key in [k for k in body if str(k).startswith("_")]:
        body.pop(key, None)
    body.pop("store", None)
    effort = body.pop("reasoning_effort", None)
    if effort is None:
        effort = body.pop("reasoning", None)
    if effort is not None:
        body.update(_thinking_fields(body.get("model"), effort))
        wire = str(effort).strip().lower()
        if (wire in ("low", "high", "max", "xhigh")
                and str(body.get("model", "")).lower().startswith(("deepseek", "qwen"))):
            body["reasoning_effort"] = "high" if wire == "xhigh" else wire
    if isinstance(body.get("thinking"), dict) and body["thinking"].get("type"):
        pass
    if not body.get("stream_options"):
        body["stream_options"] = {"include_usage": True}
    if not body.get("messages"):
        body["messages"] = []
    return body


class QuWorkStream(object):
    """包装 llm.quwork.cn 的 OpenAI SSE，兼容 wb_proxy 的消费契约。"""

    def __init__(self, raw, model, acct, pool):
        self.raw = raw
        self.model = model
        self.acct = acct
        self.pool = pool
        self._done = False
        self._closed = False
        self._finish_sent = False
        self._usage = None
        self._created = int(time.time())

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.raw.close()
        except Exception:
            pass
        try:
            self.pool.release(self.acct)
        except Exception:
            pass

    def _chunk(self, delta, finish=None, usage=None):
        payload = {
            "id": "chatcmpl-quwork",
            "object": "chat.completion.chunk",
            "created": self._created,
            "model": self.model,
            "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        }
        if usage is not None:
            payload["usage"] = usage
        return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")

    def __iter__(self):
        try:
            while not self._done:
                line = self.raw.readline()
                if not line:
                    break
                if isinstance(line, bytes):
                    text_line = line.decode("utf-8", "replace")
                else:
                    text_line = str(line)
                stripped = text_line.strip()
                if not stripped.startswith("data:"):
                    continue
                data = stripped[5:].strip()
                if not data:
                    continue
                if data == "[DONE]":
                    self._done = True
                    break
                try:
                    payload = json.loads(data)
                except Exception:
                    continue
                if not isinstance(payload, dict):
                    continue
                if isinstance(payload.get("error"), dict):
                    err = payload["error"]
                    raise QuWorkUpstreamError(
                        str(err.get("message") or data)[:300], status=502)
                usage = payload.get("usage")
                if isinstance(usage, dict):
                    self._usage = usage
                choices = payload.get("choices")
                if isinstance(choices, list) and choices:
                    choice = choices[0] if isinstance(choices[0], dict) else {}
                    if choice.get("finish_reason"):
                        self._finish_sent = True
                yield ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")
        finally:
            pass
        if not self._finish_sent:
            yield self._chunk({"content": ""}, "stop")
        if self._usage:
            yield ("data: " + json.dumps({
                "id": "chatcmpl-quwork", "object": "chat.completion.chunk",
                "created": self._created, "model": self.model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                "usage": self._usage,
            }, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"


def _raise_http(exc):
    message = _http_error_text(exc)
    if exc.code in (401, 403):
        raise QuWorkAuthError("QuWork 网关鉴权失败：%s" % message)
    if exc.code in (400, 422):
        raise QuWorkBadRequest("QuWork 网关拒绝请求：%s" % message)
    if exc.code == 429:
        raise QuWorkUpstreamError("QuWork 网关限流：%s" % message, status=429,
                                   code="RATE_LIMIT")
    raise QuWorkUpstreamError("QuWork 网关 HTTP %d: %s" % (exc.code, message),
                              status=exc.code)


def _client_chat_once(acct, body, config, requested_model):
    url = LLM_BASE.rstrip("/") + CHAT_PATH
    token = ensure_llm_token(acct, config)
    headers = _web_headers(token, json_body=True, accept="text/event-stream")
    headers["x-quwork-chat-t"] = str(int(time.time()))
    headers["x-quwork-chat-v"] = WEB_VERSION
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=float(config.get("stream_timeout_seconds", 600.0)))
    except urllib.error.HTTPError as exc:
        _raise_http(exc)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            OSError) as exc:
        raise QuWorkUnavailable("连不上 QuWork 网关：%s" % (exc,))
    ctype = str(resp.headers.get("Content-Type") or "").lower()
    if "event-stream" not in ctype:
        try:
            text = resp.read(8 * 1024 * 1024).decode("utf-8", "replace")
        finally:
            try:
                resp.close()
            except Exception:
                pass
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = {}
        if isinstance(parsed, dict) and parsed.get("error"):
            err = parsed["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise QuWorkUpstreamError(str(msg)[:300], status=502)
        # 非流的 JSON 也包成 SSE，复用同一个返回路径
        import io
        data = json.dumps(parsed if isinstance(parsed, dict) else {"error": text[:200]},
                          ensure_ascii=False)
        sse = "data: " + data + "\n\ndata: [DONE]\n\n"
        return QuWorkStream(io.BytesIO(sse.encode("utf-8")), requested_model, acct, acct.pool)
    return QuWorkStream(resp, requested_model, acct, acct.pool)


def _is_auth_error(exc):
    return isinstance(exc, QuWorkAuthError) or (getattr(exc, "status", 0) in (401, 403))


def open_chat(config, body, session_key=None, allowed_accounts=None):
    pool = pool_for(config["accounts_dir"])
    requested_model = str(body.get("model") or DEFAULT_MODEL)
    exclude = set()
    last_error = None
    wait_budget = float(config.get("busy_wait_seconds", 1000.0))
    wait_deadline = time.time() + wait_budget
    max_rounds = max(3, len(pool.accounts) + 1)
    rounds = 0
    while rounds < max_rounds:
        acct = pool.pick(model=requested_model, session_key=session_key,
                         exclude=exclude, allowed_accounts=allowed_accounts)
        if acct is None:
            busy = pool.busy_accounts(exclude=exclude, allowed_accounts=allowed_accounts)
            remaining = wait_deadline - time.time()
            if busy and remaining > 0.05:
                pool.wait_for_slot(min(remaining, 0.5))
                continue
            if busy and last_error is None:
                raise QuWorkBusy("QuWork %d 个账号并发已满，请稍后重试" % len(busy))
            break
        if not pool.acquire(acct):
            continue
        rounds += 1
        try:
            stream = _client_chat_once(acct, body, config, requested_model)
            pool.note_success(acct, model=requested_model)
            acct.mark_model_usable(requested_model)
            if session_key:
                pool.bind_session(session_key, acct.uid)
            return stream, acct, requested_model
        except QuWorkAuthError as exc:
            pool.release(acct)
            pool.note_auth_failure(acct, str(exc))
            exclude.add(acct.uid)
            last_error = exc
        except QuWorkBadRequest as exc:
            pool.release(acct)
            last_error = exc
            raise
        except QuWorkUpstreamError as exc:
            pool.release(acct)
            status = int(getattr(exc, "status", 0) or 0)
            if status == 429:
                pool.note_error(acct, str(exc), soft=True)
            elif status in (401, 403):
                pool.note_auth_failure(acct, str(exc))
            else:
                acct.mark_model_unusable(requested_model, str(exc)[:160])
                pool.note_error(acct, str(exc))
            exclude.add(acct.uid)
            last_error = exc
        except Exception as exc:
            pool.release(acct)
            raise
        try:
            pool.release(acct)
        except Exception:
            pass
    if last_error is not None:
        raise last_error
    raise RuntimeError("no usable account for %s" % requested_model)


# ---------------------------------------------------------------------------
# 管理面（/quwork/*）
# ---------------------------------------------------------------------------

def overview(config, force=False):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    return {
        "ok": True,
        "enabled": bool((config or {}).get("enabled")),
        "provider": REALM,
        "accounts": pool.list(),
        "stats": pool.stats(),
    }


def health(config, force=False):
    dir_ = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(dir_, trigger_auto=False)
    return {"ok": True, "healthy": pool.stats().get("healthy", 0),
            "accounts": len(pool.accounts)}


def test_account(config, uid):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    acct = pool.get(uid)
    if acct is None:
        raise QuWorkNotFound("QuWork 账号不存在")
    try:
        fetch_balance(acct, config)
        return {"ok": True, "message": "连接正常", "credits": acct.available_credits()}
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:200]}


def test(config):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    if not configured_config(config):
        raise QuWorkBadRequest("QuWork 出口未启用：请到设置页打开「启用 QuWork 出口」。")
    pool = pool_for(directory, trigger_auto=False)
    if not pool.accounts:
        return {"ok": False, "message": "QuWork 出口已启用，但还没有账号"}
    return {"ok": True, "accounts": len(pool.accounts), "stats": pool.stats()}


def _parse_import_item(item):
    """把粘贴的 JSON / localStorage 快照 / 裸 token 归一成账号文档。"""
    if isinstance(item, str):
        text = item.strip()
        if not text:
            raise QuWorkBadRequest("凭证为空")
        if text.startswith("{") or text.startswith("["):
            try:
                item = json.loads(text)
            except Exception:
                raise QuWorkBadRequest("凭证 JSON 解析失败")
        else:
            return _sanitize_auth_doc({"access_token": _strip_bearer(text)})
    if isinstance(item, dict):
        # 常见包裹：{input: "..."} / {"data": {...}} / 浏览器快照 {"version":2,"session":...}
        if isinstance(item.get("input"), str) and "access" not in item:
            return _parse_import_item(item["input"])
        if isinstance(item.get("data"), dict) and not item.get("session"):
            return _parse_import_item(item["data"])
        return _sanitize_auth_doc(item)
    raise QuWorkBadRequest("凭证必须是字符串或 JSON 对象")


def import_credentials(config, payload):
    """导入网页登录态。支持一条或一批。"""
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    if isinstance(payload, dict) and isinstance(payload.get("accounts"), list):
        items = payload["accounts"]
    elif isinstance(payload, list):
        items = payload
    else:
        items = [payload]
    pool = pool_for(directory, trigger_auto=False)
    imported, errors = [], []
    for item in items:
        try:
            doc = _parse_import_item(item)
            if not doc:
                raise QuWorkBadRequest("凭证缺少 accessToken")
            token = doc["access_token"]
            data = fetch_self(token)
            uid = _first_text(data, ("id", "uid", "user_id", "userId")) or doc["uid"]
            doc["uid"] = str(uid)
            if not doc.get("llm_token"):
                doc["llm_token"] = fetch_latest_token(token)
            total, detail = parse_credit(data)
            if total is not None:
                doc["credit"] = total
            doc["credit_detail"] = detail
            doc["credit_at"] = time.time()
            doc.setdefault("created_at", time.time())
            doc["updated_at"] = time.time()
            acct = pool.add(doc)
            imported.append(acct.view())
        except Exception as exc:
            errors.append({"error": str(exc)[:200]})
    return {"ok": bool(imported) and not errors, "imported": imported,
            "errors": errors}


# ---------------------------------------------------------------------------
# 网页版直接登录：手机号 + 短信验证码 / 微信扫码
# ---------------------------------------------------------------------------

class _WeChatNoRedirect(urllib.request.HTTPRedirectHandler):
    """停止在微信回跳的 302 上：Location 的 #ticket 才是要用的登录票据。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _login_request_json(url, method="GET", body=None, form=None, timeout=20.0):
    """调 QuWork 登录接口并解析 JSON；不打印、不保存响应里的 token。"""
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": WEB_USER_AGENT,
        "X-QuWork-Chat-Env": WEB_ENV,
        "X-QuWork-Chat-Version": WEB_VERSION,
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
        ACCOUNT_BASE.rstrip("/") + path, "POST", body=body, form=body if form else None,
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
            if now - float(session.get("created_at") or 0) > max(600.0, LOGIN_WECHAT_TTL_SECONDS + 60):
                _WECHAT_LOGINS.pop(sid, None)


def _wechat_authorize_uuid(state, timeout=20.0):
    """打开微信 qrconnect 页面并从 HTML 里取下本次扫码的 uuid。

    WeChat 官方页面的二维码由 uuid 生成，之后用 long.open.weixin.qq.com 的
    /connect/l/qrconnect 返回 window.wx_errcode（404 已扫码，405 已确认+wx_code）。
    这两步都不需要浏览器 cookie；扫码确认只需用户用手机微信完成。
    """
    query = urllib.parse.urlencode({
        "appid": LOGIN_WECHAT_APP_ID,
        "redirect_uri": LOGIN_WECHAT_REDIRECT_URI,
        "response_type": "code",
        "scope": "snsapi_login",
        "state": state,
    })
    req = urllib.request.Request(
        LOGIN_WECHAT_AUTH_URL + "?" + query,
        headers={"User-Agent": WEB_USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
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
    url = LOGIN_WECHAT_LONGPOLL_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": WEB_USER_AGENT,
        "Accept": "*/*",
        "Referer": "https://open.weixin.qq.com/",
    })
    try:
        with urllib.request.urlopen(
                req, timeout=timeout or LOGIN_POLL_TIMEOUT_SECONDS) as resp:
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
    url = LOGIN_WECHAT_REDIRECT_URI + "?" + urllib.parse.urlencode(
        {"code": code, "state": state})
    opener = urllib.request.build_opener(_WeChatNoRedirect)
    req = urllib.request.Request(url, headers={
        "User-Agent": WEB_USER_AGENT,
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
        "expires_at": now + LOGIN_WECHAT_TTL_SECONDS,
        "status": "pending",
        "message": "请用微信扫码，并在手机上确认登录",
        "qr_image_url": LOGIN_WECHAT_QRCODE_URL + uuid,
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
    body = {
        "phone": phone,
        "verification_code": code,
        "platform": LOGIN_PHONE_PLATFORM,
        "device_identifier": secrets.token_hex(32),
        "device_uuid": "",
        "channelId": LOGIN_CHANNEL_ID,
    }
    if wechat_token:
        body["wechat_token"] = wechat_token
    parsed = _login_api_post(LOGIN_PHONE_PATH, body)
    data = _login_data(parsed, "手机号登录失败")
    account = _complete_login_account(config, data, "phone")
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


def handle_admin(app, handler, path, payload):
    """`/quwork/*` 面板接口（只接受面板会话）。"""
    if not handler._panel_ok():
        return handler._error(401, "panel password required",
                              "invalid_request_error")
    cfg = load_config(app.ACCOUNTS_DIR)
    payload = payload if isinstance(payload, dict) else {}
    try:
        if path == "/quwork/test":
            return handler._json(200, test(cfg))
        if path in ("/quwork/overview", "/quwork/accounts"):
            return handler._json(200, overview(cfg, force=True))
        if path == "/quwork/accounts/import":
            return handler._json(200, import_credentials(cfg, payload))
        if path == "/quwork/accounts/login/sms/send":
            return handler._json(200, send_login_code(payload))
        if path == "/quwork/accounts/login/sms":
            return handler._json(200, phone_login(cfg, payload))
        if path == "/quwork/accounts/login/wechat/start":
            return handler._json(200, wechat_login_start(cfg))
        if path == "/quwork/accounts/login/wechat/poll":
            return handler._json(200, wechat_login_poll(cfg, payload))
        if path == "/quwork/accounts/login/wechat/cancel":
            return handler._json(200, wechat_login_cancel(payload))
        if path == "/quwork/desktop/scan":
            return handler._json(200, desktop_scan(cfg))
        if path == "/quwork/desktop/import":
            return handler._json(200, desktop_import(cfg, payload.get("paths")))
        if path == "/quwork/desktop/import-default":
            return handler._json(200, desktop_import(cfg))
        uid = str(payload.get("uid") or "").strip()
        if path == "/quwork/credits/refresh":
            return handler._json(200, refresh_credits(cfg, payload.get("uids")))
        if path == "/quwork/accounts/credits":
            return handler._json(200, credit_detail(cfg, uid))
        if path == "/quwork/accounts/checkin":
            return handler._json(200, checkin(cfg, uid, uids=payload.get("uids")))
        if path == "/quwork/models/refresh":
            return handler._json(200, refresh_models(cfg))
        pool = pool_for(app.ACCOUNTS_DIR, trigger_auto=False)
        if path == "/quwork/accounts/enable":
            return handler._json(200, {"ok": pool.enable(uid)})
        if path == "/quwork/accounts/disable":
            pool.disable(uid)
            return handler._json(200, {"ok": True})
        if path == "/quwork/accounts/delete":
            return handler._json(200, {"ok": pool.remove(uid)})
        if path == "/quwork/accounts/test":
            return handler._json(200, test_account(cfg, uid))
        if path == "/quwork/accounts/note":
            return handler._json(200, {"ok": pool.set_note(uid, payload.get("note"))})
        if path == "/quwork/accounts/group":
            return handler._json(200, {"ok": pool.set_group(uid, payload.get("group"))})
        if path == "/quwork/accounts/weight":
            return handler._json(200, {"ok": pool.set_weight(uid, payload.get("weight"))})
        if path == "/quwork/accounts/disabled-models":
            return handler._json(200, {"ok": pool.set_disabled_models(
                uid, payload.get("models"))})
        if path == "/quwork/accounts/tasks":
            return handler._json(200, {"ok": pool.set_tasks_enabled(
                uid, payload.get("enabled", True))})
        if path == "/quwork/accounts/clear-cooldown":
            return handler._json(200, {"ok": pool.clear_cooldown(uid)})
        if path == "/quwork/accounts/set-all":
            enabled = bool(payload.get("enabled", True))
            uids = payload.get("uids") or []
            for target in uids:
                if enabled:
                    pool.enable(target)
                else:
                    pool.disable(target)
            return handler._json(200, {"ok": True})
        if path == "/quwork/accounts/delete-batch":
            for target in payload.get("uids") or []:
                pool.remove(target)
            return handler._json(200, {"ok": True})
        if path == "/quwork/keepalive":
            return handler._json(200, keepalive(cfg))
        return handler._error(404, "unknown quwork endpoint", "invalid_request_error")
    except QuWorkNotFound as exc:
        return handler._error(404, str(exc), "invalid_request_error")
    except QuWorkBadRequest as exc:
        return handler._error(400, str(exc), "invalid_request_error")
    except QuWorkError as exc:
        return handler._error(502, str(exc), "invalid_request_error")


# ---------------------------------------------------------------------------
# 与其它模块对接的便利函数
# ---------------------------------------------------------------------------

def account_count(accounts_dir):
    try:
        return len(pool_for(accounts_dir, trigger_auto=False).accounts)
    except Exception:
        return 0
