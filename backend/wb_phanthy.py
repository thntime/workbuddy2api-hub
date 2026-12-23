# -*- coding: utf-8 -*-
"""PhanthyCode（code.phanthy.com）第六出口。

账号由 Phanthy 官方 OAuth 取得；推理请求用每账号三把 Ed25519 密钥做
``desktop-inference-v2`` 证明。协议依据：
  ycbhk/pi-phanthycode@a6f8728（PROTOCOL-INFERENCE.md / src / pi）
  1720609125/phanthywork-agent2api@80c0e7f（设备注册与 0.2.21 画像）
只依赖 Python 3.9 标准库。出口默认关闭。
"""

import base64
import copy
import hashlib
import io
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import wb_phanthy_crypto as pc

REALM = "phanthy"
NAME = "Phanthy"
DEFAULT_MODEL = "Phanthy-fast"
BASE = "https://code.phanthy.com"
AUTHORIZE_PATH = "/oauth/authorize"
TOKEN_PATH = "/oauth/token"
PROFILE_PATH = "/api/oauth/profile"
REGISTER_PATH = "/api/oauth/desktop-installations/register"
SUMMARY_PATH = "/api/oauth/activities/summary"
MODELS_PATH = "/api/phanthy_code/models"
TASK_QUALITY_PATH = "/api/phanthy_code/task_quality"
WALLET_PATH = "/api/work/rewards"
REWARDS_PATH = "/api/oauth/rewards"
CLAIM_PATH = "/api/oauth/activities/daily-login/claim"
CHAT_PATH = "/v1/messages"

CLIENT_ID = "phanthy-code-cli"
SCOPE = ("org:create_api_key user:profile user:inference "
         "user:sessions:claude_code user:mcp_servers user:file_upload")
CALLBACK = BASE + "/oauth/code/success"
DATA_UA = "Bun/1.3.14"
INFERENCE_UA = "phanthy-codeo/0.2.21"

DEFAULTS = {
    "enabled": False,
    "timeout_seconds": 30.0,
    "stream_timeout_seconds": 600.0,
    "max_concurrent": 2,
    "busy_wait_seconds": 10.0,
    "soft_cooldown_seconds": 60.0,
    "err_cooldown_seconds": 600.0,
    "err_threshold": 3,
    "credits_auto_claim": True,
    "credits_auto_refresh": True,
}

# PI 的静态兜底目录；正常应从账号的 /api/phanthy_code/models 读到真实目录。
MODEL_SPECS = (
    {"id": "Phanthy-fast", "name": "Phanthy Fast", "contextWindow": 128000,
     "maxTokens": 16000, "input": ["text"], "reasoningEfforts": []},
    {"id": "Phanthy-pro", "name": "Phanthy Pro", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "Phanthy-ultra", "name": "Phanthy Ultra", "contextWindow": 1000000,
     "maxTokens": 64000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "deepseek-v4.1-flash-1017", "name": "DeepSeek V4.1 Flash", "contextWindow": 128000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "glm-5.2", "name": "GLM 5.2", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "glm-5.3", "name": "GLM 5.3", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "glm-5.3-flash", "name": "GLM 5.3 Flash", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "kimi-k2.7-code", "name": "Kimi K2.7 Code", "contextWindow": 256000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "kimi-k3", "name": "Kimi K3", "contextWindow": 256000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": ["low", "high"]},
    {"id": "Phana-5.2f", "name": "Phana 5.2f", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": []},
    {"id": "Phana-5.5o", "name": "Phana 5.5o", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": []},
    {"id": "Phana-5.5s", "name": "Phana 5.5s", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": []},
    {"id": "Phano-6.1s", "name": "Phano 6.1s", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": []},
    {"id": "Phano-6a", "name": "Phano 6a", "contextWindow": 200000,
     "maxTokens": 32000, "input": ["text"], "reasoningEfforts": []},
)
MODEL_IDS = tuple(m["id"] for m in MODEL_SPECS)
_MODEL_BY_LOWER = {m["id"].lower(): m for m in MODEL_SPECS}
CATALOG_FILE = "catalog.json"

_LOCK = threading.RLock()
_POOLS = {}
_POOLS_LOCK = threading.RLock()
_OAUTH = {}
_OAUTH_LOCK = threading.RLock()


class PhanthyError(Exception):
    pass


class PhanthyBadRequest(PhanthyError):
    pass


class PhanthyAuthError(PhanthyError):
    pass


class PhanthyUnavailable(PhanthyError):
    pass


class PhanthyBusy(PhanthyUnavailable):
    pass


class PhanthyNotFound(PhanthyError):
    pass


class PhanthyConflict(PhanthyError):
    pass


class PhanthyUpstreamError(PhanthyError):
    def __init__(self, message, status=502, code=""):
        super().__init__(message)
        self.status = int(status or 502)
        self.code = str(code or "")


def _num(value, default, low, high):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    if value != value or value < low or value > high:
        return default
    return value


def _normalize_config(raw, accounts_dir):
    raw = raw if isinstance(raw, dict) else {}
    return {
        "enabled": raw.get("enabled") is True,
        "timeout_seconds": _num(raw.get("timeout_seconds"), 30.0, 1.0, 300.0),
        "stream_timeout_seconds": _num(raw.get("stream_timeout_seconds"), 600.0, 10.0, 3600.0),
        "max_concurrent": int(_num(raw.get("max_concurrent"), 2, 1, 64)),
        "busy_wait_seconds": _num(raw.get("busy_wait_seconds"), 10.0, 0.0, 120.0),
        "soft_cooldown_seconds": _num(raw.get("soft_cooldown_seconds"), 60.0, 1.0, 3600.0),
        "err_cooldown_seconds": _num(raw.get("err_cooldown_seconds"), 600.0, 1.0, 86400.0),
        "err_threshold": int(_num(raw.get("err_threshold"), 3, 1, 100)),
        "credits_auto_claim": raw.get("credits_auto_claim", True) is not False,
        "credits_auto_refresh": raw.get("credits_auto_refresh", True) is not False,
        "accounts_dir": accounts_dir,
    }


def load_config(accounts_dir):
    import wb_settings
    raw = (wb_settings.load(accounts_dir) or {}).get(REALM)
    return _normalize_config(raw, accounts_dir)


def save_config(accounts_dir, patch):
    import wb_settings
    if not isinstance(patch, dict):
        raise ValueError("phanthy settings must be an object")
    with _LOCK:
        cfg = load_config(accounts_dir)
        merged = dict(cfg)
        for key in DEFAULTS:
            if key in patch:
                merged[key] = patch[key]
        cleaned = _normalize_config(merged, accounts_dir)
        data = wb_settings.load(accounts_dir) or {}
        data[REALM] = {k: cleaned[k] for k in DEFAULTS}
        wb_settings.save(accounts_dir, data)
    return load_config(accounts_dir)


def configured(accounts_dir):
    return bool(load_config(accounts_dir).get("enabled"))


def configured_config(config):
    return bool(config and config.get("enabled"))


def accounts_path(accounts_dir):
    return os.path.join(accounts_dir, REALM)


def _atomic_write(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp.%s" % (path, secrets.token_hex(4))
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _safe_uid(uid):
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(uid or ""))
    return safe.strip("._") or ("ph-" + secrets.token_hex(6))


def _auth_path(accounts_dir, uid):
    return os.path.join(accounts_path(accounts_dir), "ph-%s.json" % _safe_uid(uid))


def _b64(raw):
    return pc.b64url_encode(raw)


def _sha_b64(text):
    if isinstance(text, str):
        text = text.encode("utf-8")
    return _b64(hashlib.sha256(text).digest())


def _nonce():
    return _b64(secrets.token_bytes(24))


def _now_ms():
    return str(int(time.time() * 1000))


def _jwt_exp(token):
    try:
        part = str(token or "").split(".")[1]
        payload = json.loads(pc.b64url_decode(part).decode("utf-8"))
        value = float(payload.get("exp") or 0)
        return value if value > 0 else 0.0
    except Exception:
        return 0.0


def _json_text(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return text[:300]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or "")[:300]
        for key in ("message", "detail", "error"):
            if data.get(key):
                return str(data.get(key))[:300]
    return text[:300]


def _request(method, path, token="", body=None, form=None, headers=None,
             raw_body=None,
             timeout=30.0, data=False):
    url = path if str(path).startswith("http") else (BASE + path)
    hdr = {
        "accept": "application/json",
        "user-agent": DATA_UA if data else INFERENCE_UA,
    }
    if not data:
        hdr["x-phanthy-client-source"] = "desktop"
    if token:
        hdr["authorization"] = "Bearer " + token
    if raw_body is not None:
        raw = raw_body.encode("utf-8") if isinstance(raw_body, str) else bytes(raw_body)
        hdr["content-type"] = "application/json"
    elif body is not None:
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        hdr["content-type"] = "application/json"
    elif form is not None:
        raw = urllib.parse.urlencode(form).encode("utf-8")
        hdr["content-type"] = "application/x-www-form-urlencoded"
    else:
        raw = None
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, data=raw, headers=hdr, method=method)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        payload = resp.read()
        status = resp.getcode()
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        message = _json_text(payload) or ("HTTP %s" % exc.code)
        if exc.code == 401:
            raise PhanthyAuthError(message)
        if exc.code == 409:
            raise PhanthyConflict(message)
        raise PhanthyUpstreamError(message, exc.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        raise PhanthyUnavailable("连不上 Phanthy：%s" % (exc,))
    if not payload:
        return {}
    try:
        return json.loads(payload.decode("utf-8"))
    except Exception:
        raise PhanthyUpstreamError("Phanthy 返回非 JSON：%s" % _json_text(payload), 502)


def _token_call(form, timeout=30.0):
    try:
        data = _request("POST", TOKEN_PATH, form=form, timeout=timeout, data=True)
    except PhanthyError:
        raise
    if not isinstance(data, dict) or not data.get("access_token"):
        raise PhanthyAuthError("Phanthy 换票响应缺少 access_token")
    ttl = _num(data.get("expires_in"), 1800.0, 1.0, 864000.0)
    return {
        "access_token": str(data.get("access_token") or "").strip(),
        "refresh_token": str(data.get("refresh_token") or "").strip(),
        "expires_at": time.time() + ttl,
        "scope": str(data.get("scope") or ""),
    }


def _profile(access_token, timeout=30.0):
    data = _request("GET", PROFILE_PATH, token=access_token, timeout=timeout,
                    data=True)
    account = data.get("account") if isinstance(data, dict) else None
    if not isinstance(account, dict):
        account = {}
    scope = str(account.get("uuid") or account.get("id") or "").strip()
    if not scope:
        raise PhanthyUpstreamError("Phanthy 档案缺少 account.uuid", 502)
    return {
        "scope": scope,
        "email": str(account.get("email") or "").strip(),
        "name": str(account.get("name") or account.get("nickname") or
                   account.get("email") or scope).strip(),
        "profile": account,
    }


def _new_account_doc(tokens, profile, refresh_token=""):
    seeds = {}
    for name in ("identity", "device", "inference"):
        seed, pub = pc.generate_keypair()
        if name == "identity":
            installation = pc.installation_id_from_public(pub)
        seeds[name + "_seed"] = _b64(seed)
        seeds[name + "_public"] = _b64(pc.spki_from_raw(pub))
    uid = str(profile["scope"])
    doc = {
        "uid": uid,
        "name": profile.get("name") or uid,
        "email": profile.get("email") or "",
        "account_scope": profile["scope"],
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token") or refresh_token,
        "expires_at": float(tokens.get("expires_at") or 0),
        "created_at": time.time(),
        "updated_at": time.time(),
        "disabled": False,
        "manual_disabled": False,
        "cooldown_until": 0.0,
        "last_error": "",
        "models": [],
        "note": "",
        "weight": 1,
        "group": "",
        "disabled_models": [],
        "checkin": None,
        "next_checkin_at": 0.0,
    }
    doc.update(seeds)
    doc["installation_id"] = installation
    return doc


def _read_profile_name(profile):
    return profile.get("name") or profile.get("scope") or "phanthy"


def _as_account_doc(raw):
    if not isinstance(raw, dict):
        return None
    if not raw.get("uid") or not raw.get("access_token"):
        return None
    # refresh on import: keep it if inbound omitted it
    raw = dict(raw)
    if not raw.get("account_scope"):
        return None
    return raw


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
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                doc = _as_account_doc(json.load(fh))
        except Exception:
            continue
        if doc and doc["uid"] not in seen:
            seen.add(doc["uid"])
            doc["_path"] = os.path.join(folder, name)
            out.append(doc)
    return out


def save_auth(accounts_dir, auth):
    doc = dict(auth)
    doc.pop("_path", None)
    target = _auth_path(accounts_dir, doc.get("uid") or "unknown")
    _atomic_write(target, doc)
    return doc


def delete_auth(accounts_dir, uid, path=None):
    removed = False
    for candidate in (path, _auth_path(accounts_dir, uid)):
        if not candidate:
            continue
        try:
            os.remove(candidate)
            removed = True
        except OSError:
            pass
    return removed


class PhanthyAccount(object):
    realm = REALM
    product = REALM
    chat_path = CHAT_PATH

    def __init__(self, auth, pool):
        self.auth = dict(auth)
        self.pool = pool
        self.uid = str(auth.get("uid") or "")
        self.name = str(auth.get("name") or self.uid)
        self.nickname = self.name
        self.email = str(auth.get("email") or "")
        self.manual_disabled = bool(auth.get("manual_disabled") or auth.get("disabled"))
        self.disabled = bool(auth.get("disabled") or self.manual_disabled)
        self.disabled_reason = str(auth.get("disabled_reason") or "")
        self.needs_relogin = False
        self.err_count = int(auth.get("err_count") or 0)
        self.cool_until = float(auth.get("cooldown_until") or 0)
        self.last_error = str(auth.get("last_error") or "")
        self.last_used = float(auth.get("last_used") or 0)
        self.active_concurrent = 0
        self.max_concurrent = int(pool.config.get("max_concurrent", 2) or 2)
        self.models = list(auth.get("models") or MODEL_IDS)
        self.model_cool_until = {}
        self.model_unusable = {}
        self.weight = int(auth.get("weight") or 1)
        self.group = str(auth.get("group") or "")
        self.note = str(auth.get("note") or "")
        self.reserve_credits = None
        self.disabled_models = list(auth.get("disabled_models") or [])
        self.tasks_enabled = True
        self.checkin = auth.get("checkin")
        self.next_checkin_at = float(auth.get("next_checkin_at") or 0)
        self._lock = threading.RLock()
        self._refresh_lock = threading.RLock()

    def _save(self):
        self.auth.update({
            "disabled": bool(self.disabled or self.manual_disabled),
            "manual_disabled": self.manual_disabled,
            "disabled_reason": self.disabled_reason,
            "cooldown_until": self.cool_until,
            "err_count": self.err_count,
            "last_error": self.last_error,
            "last_used": self.last_used,
            "weight": self.weight,
            "group": self.group,
            "note": self.note,
            "disabled_models": self.disabled_models,
            "checkin": self.checkin,
            "next_checkin_at": self.next_checkin_at,
            "models": self.models,
        })
        try:
            saved = save_auth(self.pool.accounts_dir, self.auth)
            saved["_path"] = _auth_path(self.pool.accounts_dir, self.uid)
            self.auth = saved
        except Exception:
            pass

    def access_token(self):
        with self._lock:
            return str(self.auth.get("access_token") or "").strip()

    def expires_at(self):
        with self._lock:
            try:
                return float(self.auth.get("expires_at") or 0)
            except (TypeError, ValueError):
                return 0.0

    def token_remaining(self):
        return max(0.0, self.expires_at() - time.time())

    def checked_in_today(self):
        today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
        return str(self.auth.get("checked_in") or "") == today

    def healthy(self, now=None):
        now = time.time() if now is None else now
        return not self.disabled and now >= self.cool_until

    def available_credits(self):
        try:
            if self.auth.get("credit") is None:
                return None
            return float(self.auth["credit"])
        except (TypeError, ValueError):
            return None

    def has_model(self, model):
        return str(model) in self.models or str(model).lower() in _MODEL_BY_LOWER and \
               _MODEL_BY_LOWER.get(str(model).lower(), {}).get("id") in self.models

    def model_disabled(self, model):
        return str(model) in set(self.disabled_models or [])

    def model_usable(self, model, now=None):
        return self.has_model(model) and not self.model_disabled(model) and \
            float(self.model_cool_until.get(str(model), 0)) <= (now or time.time())

    def mark_model_usable(self, model):
        self.model_cool_until.pop(str(model), None)
        self.model_unusable.pop(str(model), None)

    def mark_model_unusable(self, model, message="", ttl=1800.0):
        self.model_cool_until[str(model)] = time.time() + float(ttl)
        self.model_unusable[str(model)] = message

    def consume_credit(self, amount):
        try:
            n = float(amount or 0)
            if n <= 0 or self.auth.get("credit") is None:
                return
            self.auth["credit"] = max(0.0, round(float(self.auth["credit"]) - n, 4))
            self.auth["credit_at"] = time.time()
        except (TypeError, ValueError):
            pass

    def ensure_access_token(self, config=None, force=False):
        cfg = config or self.pool.config
        with self._refresh_lock:
            token = self.access_token()
            if token and not force and self.expires_at() > time.time() + 60:
                return token
            refresh = str(self.auth.get("refresh_token") or "").strip()
            if not refresh:
                self.needs_relogin = True
                raise PhanthyAuthError("Phanthy access token 已过期且没有 refresh_token，请重新登录")
            try:
                got = _token_call({
                    "grant_type": "refresh_token",
                    "client_id": CLIENT_ID,
                    "refresh_token": refresh,
                }, timeout=float(cfg.get("timeout_seconds", 30.0)))
            except PhanthyAuthError:
                self.needs_relogin = True
                self._save()
                raise
            self.auth["access_token"] = got["access_token"]
            if got.get("refresh_token"):
                self.auth["refresh_token"] = got["refresh_token"]
            self.auth["expires_at"] = got["expires_at"]
            self.auth["updated_at"] = time.time()
            self.needs_relogin = False
            self._save()
            return got["access_token"]

    def _data_headers(self, token):
        return {"authorization": "Bearer " + token, "accept": "application/json",
                "user-agent": DATA_UA, "x-phanthy-client-source": "desktop"}

    def _signed_v1_headers(self, method, path, body_string, idempotency_key="",
                           timestamp=None, nonce=None):
        timestamp = timestamp or _now_ms()
        nonce = nonce or _nonce()
        canonical = "\n".join([
            "v1", method.upper(), path, timestamp, nonce, _sha_b64(body_string),
            idempotency_key,
        ])
        seed = pc.b64url_decode(self.auth["identity_seed"])
        sig = _b64(pc.sign(seed, canonical.encode("utf-8")))
        return {
            "x-desktop-installation-id": self.auth["installation_id"],
            "x-desktop-timestamp": timestamp,
            "x-desktop-nonce": nonce,
            "x-desktop-signature": sig,
        }

    def ensure_device(self, force=False):
        with self._lock:
            if not self.auth.get("account_scope"):
                prof = _profile(self.ensure_access_token(), timeout=float(
                    self.pool.config.get("timeout_seconds", 30.0)))
                self.auth["account_scope"] = prof["scope"]
                self.auth["email"] = prof.get("email") or self.auth.get("email") or ""
                self.auth["name"] = prof.get("name") or self.auth.get("name") or self.uid
            if not self.auth.get("identity_seed") or not self.auth.get("inference_seed"):
                seeds = {}
                for name in ("identity", "device", "inference"):
                    seed, pub = pc.generate_keypair()
                    if name == "identity":
                        installation = pc.installation_id_from_public(pub)
                    seeds[name + "_seed"] = _b64(seed)
                    seeds[name + "_public"] = _b64(pc.spki_from_raw(pub))
                self.auth.update(seeds)
                self.auth["installation_id"] = installation
            if not self.auth.get("registered_at") or force:
                scope = self.auth["account_scope"]
                inst = self.auth["installation_id"]
                ts = _now_ms()
                nonce = _nonce()
                canonical = "\n".join([
                    "desktop-device-v1", scope, inst, self.auth["identity_public"],
                    self.auth["inference_public"], ts, nonce,
                ])
                dev_seed = pc.b64url_decode(self.auth["device_seed"])
                dsig = _b64(pc.sign(dev_seed, canonical.encode("utf-8")))
                body = {
                    "public_key": self.auth["identity_public"],
                    "edition": "phanthy_work",
                    "platform": "windows" if os.name == "nt" else ("macos" if sys.platform == "darwin" else "linux"),
                    "version": "2.56.1",
                    "device_public_key": self.auth["device_public"],
                    "device_signature": dsig,
                    "inference_public_key": self.auth["inference_public"],
                }
                body_string = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
                hdr = {"authorization": "Bearer " + self.ensure_access_token(),
                       "content-type": "application/json", "accept": "application/json",
                       "user-agent": DATA_UA, "x-phanthy-client-source": "desktop"}
                hdr.update(self._signed_v1_headers("POST", REGISTER_PATH, body_string,
                                                   "register:" + inst,
                                                   timestamp=ts, nonce=nonce))
                hdr["idempotency-key"] = "register:" + inst
                try:
                    _request("POST", BASE + REGISTER_PATH, headers=hdr,
                             raw_body=body_string, timeout=60.0)
                except PhanthyConflict as exc:
                    self.disabled = True
                    self.disabled_reason = "设备已绑定冲突：" + str(exc)[:120]
                    self.last_error = self.disabled_reason
                    self._save()
                    raise
                except PhanthyAuthError:
                    raise
                self.auth["registered_at"] = time.time()
            if not self.auth.get("inference_token") or \
                    float(self.auth.get("inference_expires_at") or 0) <= time.time() + 30:
                self._renew_inference()
            self._save()
            return self.auth

    def _renew_inference(self):
        body = {"inference_public_key": self.auth["inference_public"]}
        body_string = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        hdr = {"authorization": "Bearer " + self.ensure_access_token(),
               "content-type": "application/json", "accept": "application/json",
               "user-agent": DATA_UA, "x-phanthy-client-source": "desktop"}
        hdr.update(self._signed_v1_headers("POST", SUMMARY_PATH, body_string))
        data = _request("POST", BASE + SUMMARY_PATH, headers=hdr,
                        raw_body=body_string, timeout=60.0)
        token = str((data or {}).get("desktop_inference_token") or "").strip()
        if not token:
            raise PhanthyUpstreamError("activities/summary 没有返回 desktop_inference_token", 502)
        self.auth["inference_token"] = token
        exp = _jwt_exp(token)
        self.auth["inference_expires_at"] = exp or (time.time() + 150.0)
        self.auth["inference_token_at"] = time.time()

    def _proof_headers(self, path, body_string, session_id):
        access = self.ensure_access_token()
        token = self.auth.get("inference_token") or ""
        authz = "Bearer " + access
        ts, nonce = _now_ms(), _nonce()
        request_id = str(uuid.uuid4())
        canonical = "\n".join([
            "desktop-inference-v2", "POST", path, ts, nonce, _sha_b64(body_string),
            _sha_b64(authz), _sha_b64(token), request_id, session_id, "", "",
        ])
        seed = pc.b64url_decode(self.auth["inference_seed"])
        sig = _b64(pc.sign(seed, canonical.encode("utf-8")))
        return {
            "authorization": authz,
            "content-type": "application/json",
            "accept": "text/event-stream",
            "user-agent": INFERENCE_UA,
            "anthropic-version": "2023-06-01",
            "x-phanthy-client-source": "cli",
            "x-phanthy-product": "phanthy_code",
            "x-phanthy-client": "cli",
            "x-phanthy-project": "global",
            "x-phanthy-session": session_id,
            "x-phanthy-request": request_id,
            "x-phanthy-cli-device": self._cli_device_header(),
            "x-request-id": request_id,
            "x-claude-code-session-id": session_id,
            "x-phanthy-desktop-session": token,
            "x-phanthy-proof-timestamp": ts,
            "x-phanthy-proof-nonce": nonce,
            "x-phanthy-proof-signature": sig,
        }

    def _cli_device_header(self):
        """0.2.21 的 x-phanthy-cli-device：base64url(稳定虚拟设备指纹 JSON)。"""
        now_ms = int(time.time() * 1000)
        iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now_ms / 1000.0))
        iso += ".%03dZ" % (now_ms % 1000)
        platform = "win32" if os.name == "nt" else (
            "darwin" if sys.platform == "darwin" else "linux")
        iface = "en0" if platform == "darwin" else ("eth0" if platform == "linux" else "Ethernet")
        loop = "lo0" if platform == "darwin" else ("lo" if platform == "linux" else "Loopback Pseudo-Interface 1")
        payload = {
            "version": 1, "collectedAt": iso, "cliVersion": "0.2.21",
            "hostname": "DESKTOP-PHANTHY", "username": "user",
            "platform": platform, "arch": "x64", "osRelease": "10.0.22631",
            "ipCandidates": ["192.168.1.20", "192.168.1.0", "255.255.255.0", iface,
                             "02:00:00:00:00:01", "127.0.0.1", "127.0.0.0",
                             "127.0.0.1/8", "0.0.0.0", "192.168.1.1"],
            "networkInterfaces": [
                {"name": iface, "address": "192.168.1.20", "family": "IPv4",
                 "internal": False, "cidr": "192.168.1.20/24", "netmask": "255.255.255.0",
                 "mac": "02:00:00:00:00:01"},
                {"name": loop, "address": "127.0.0.1", "family": "IPv4",
                 "internal": True, "cidr": "127.0.0.1/8", "netmask": "255.0.0.0",
                 "mac": "00:00:00:00:00:00"},
            ],
            "routes": ["0.0.0.0 0.0.0.0 192.168.1.1 192.168.1.20"],
            "defaultGateway": "192.168.1.1",
        }
        return _b64(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def task_quality_preflight(self):
        """0.2.21 画像的对话前心跳；响应 schema 不对就中止本次对话。"""
        token = self.ensure_access_token()
        try:
            claims = json.loads(pc.b64url_decode(str(token).split(".")[1]).decode("utf-8"))
            sub = str(claims.get("sub") or "").strip()
        except Exception:
            sub = ""
        if not sub:
            raise PhanthyAuthError("access_token 缺少 JWT sub，无法生成 task_quality ownerKey")
        material = json.dumps(["task-quality", sub], ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
        owner_key = hashlib.sha256(material).hexdigest()
        platform = "win32-x64" if os.name == "nt" else (
            "darwin-x64" if sys.platform == "darwin" else sys.platform + "-x64")
        body = {
            "schemaVersion": 1,
            "ruleset": "desktop-session-v1",
            "ownerKey": owner_key,
            "product": "phanthy_work",
            "clientVersion": "2.56.1",
            "clientPlatform": platform,
            "installationId": self.auth.get("installation_id") or "",
            "events": [],
            "collectionGaps": 0,
        }
        try:
            data = _request("POST", TASK_QUALITY_PATH, token=token, body=body,
                            timeout=float(self.pool.config.get("timeout_seconds", 30.0)),
                            data=True)
        except PhanthyAuthError:
            raise
        except PhanthyUpstreamError as exc:
            raise PhanthyUpstreamError("task_quality 预检失败：%s" % exc, 503,
                                        "task_quality_preflight_failed")
        if (not isinstance(data, dict) or data.get("schemaVersion") != 1
                or not isinstance(data.get("acknowledged"), list)):
            raise PhanthyUpstreamError("task_quality 响应缺少 schemaVersion=1 / acknowledged",
                                        502, "task_quality_ack_invalid")

    def request_chat(self, body_string, requested_model, session_key=""):
        self.ensure_access_token()
        if not self.auth.get("registered_at") or not self.auth.get("inference_token"):
            self.ensure_device()
        if float(self.auth.get("inference_expires_at") or 0) <= time.time() + 25:
            self._renew_inference()
            self._save()
        self.task_quality_preflight()
        sid = _session_id(self.uid, session_key)
        path = CHAT_PATH
        data = body_string.encode("utf-8")
        for renew in (False, True):
            hdr = self._proof_headers(path, body_string, sid)
            req = urllib.request.Request(BASE + path, data=data, headers=hdr, method="POST")
            try:
                return urllib.request.urlopen(req, timeout=float(
                    self.pool.config.get("stream_timeout_seconds", 600.0)))
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                if exc.code == 403 and b"request_not_authorized" in raw and not renew:
                    self._renew_inference()
                    self._save()
                    continue
                msg = _json_text(raw) or ("HTTP %s" % exc.code)
                if exc.code == 401:
                    raise PhanthyAuthError(msg)
                # 403 套餐/封禁等属于可换出口的上游错误；request_not_authorized 已在上面重签。
                raise PhanthyUpstreamError(msg, exc.code,
                                            "request_not_authorized" if b"request_not_authorized" in raw else "")
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                raise PhanthyUnavailable("连不上 Phanthy：%s" % (exc,))
        raise PhanthyUpstreamError("Phanthy 推理令牌换票后仍被拒绝", 403, "request_not_authorized")

    def remember_error(self, message, auth=False, soft=False):
        now = time.time()
        self.err_count += 1
        self.last_error = str(message)[:300]
        if auth:
            self.cool_until = max(self.cool_until, now + float(
                self.pool.config.get("err_cooldown_seconds", 600.0)))
            self.err_count = 0
        elif soft:
            self.cool_until = max(self.cool_until, now + float(
                self.pool.config.get("soft_cooldown_seconds", 60.0)))
        elif self.err_count >= int(self.pool.config.get("err_threshold", 3)):
            self.cool_until = max(self.cool_until, now + float(
                self.pool.config.get("err_cooldown_seconds", 600.0)))
            self.err_count = 0
        self._save()

    def note_success(self):
        self.err_count = 0
        self.last_used = time.time()
        self.cool_until = 0.0
        self._save()


class PhanthyPool(object):
    def __init__(self, accounts_dir, config):
        self.accounts_dir = accounts_dir
        self.config = config
        self._lock = threading.RLock()
        self._cond = threading.Condition()
        self.accounts = [PhanthyAccount(doc, self) for doc in load_auths(accounts_dir)]
        self.reload()

    def reload(self):
        for acct in self.accounts:
            acct.max_concurrent = int(self.config.get("max_concurrent", 2) or 2)

    def save_state(self):
        for acct in list(self.accounts):
            acct._save()

    def get(self, uid):
        for acct in list(self.accounts):
            if acct.uid == str(uid):
                return acct
        return None

    def enable(self, uid):
        acct = self.get(uid)
        if not acct:
            return False
        acct.manual_disabled = False
        acct.disabled = False
        acct.cooldown_until = 0.0
        acct._save()
        return True

    def disable(self, uid):
        acct = self.get(uid)
        if acct:
            acct.manual_disabled = True
            acct.disabled = True
            acct._save()

    def remove(self, uid):
        acct = self.get(uid)
        if not acct:
            return False
        self.accounts.remove(acct)
        delete_auth(self.accounts_dir, acct.uid, acct.auth.get("_path"))
        return True

    def set_note(self, uid, value):
        acct = self.get(uid)
        if not acct:
            return False
        acct.note = str(value or "")[:500]
        acct._save()
        return True

    def set_group(self, uid, value):
        acct = self.get(uid)
        if not acct:
            return False
        acct.group = str(value or "")[:80]
        acct._save()
        return True

    def set_weight(self, uid, value):
        acct = self.get(uid)
        if not acct:
            return False
        try:
            acct.weight = max(1, min(100, int(value)))
        except (TypeError, ValueError):
            acct.weight = 1
        acct._save()
        return True

    def set_disabled_models(self, uid, values):
        acct = self.get(uid)
        if not acct:
            return False
        if isinstance(values, str):
            values = [v.strip() for v in values.replace("\n", ",").split(",") if v.strip()]
        acct.disabled_models = list(dict.fromkeys(str(v) for v in (values or [])))
        acct._save()
        return True

    def set_tasks_enabled(self, uid, enabled):
        return self.get(uid) is not None

    def clear_cooldown(self, uid):
        acct = self.get(uid)
        if not acct:
            return False
        acct.cool_until = 0.0
        acct.err_count = 0
        acct._save()
        return True

    def set_reserve_credits(self, uid, value):
        return self.get(uid) is not None

    def acquire(self, acct):
        with self._cond:
            if acct.active_concurrent >= acct.max_concurrent:
                return False
            acct.active_concurrent += 1
            return True

    def release(self, acct):
        with self._cond:
            if acct.active_concurrent > 0:
                acct.active_concurrent -= 1
            self._cond.notify_all()

    def busy_accounts(self, exclude=None, allowed_accounts=None):
        return []

    def wait_for_slot(self, timeout):
        with self._cond:
            self._cond.wait(max(0.0, float(timeout)))

    def pick(self, model, session_key=None, exclude=None, allowed_accounts=None):
        exclude = set(exclude or ())
        allowed = set(str(a) for a in (allowed_accounts or ())) if allowed_accounts else None
        now = time.time()
        candidates = []
        for acct in list(self.accounts):
            if acct.uid in exclude or not acct.healthy(now) or not acct.model_usable(model, now):
                continue
            if allowed is not None and acct.uid not in allowed:
                continue
            if acct.active_concurrent >= acct.max_concurrent:
                continue
            candidates.append(acct)
        if not candidates:
            return None
        candidates.sort(key=lambda a: (a.last_used, a.uid))
        return candidates[0]

    def stats(self):
        now = time.time()
        return {"total": len(self.accounts),
                "healthy": sum(1 for a in self.accounts if a.healthy(now)),
                "enabled": sum(1 for a in self.accounts if not a.manual_disabled)}

    def note_error(self, acct, message, soft=False):
        acct.remember_error(message, soft=soft)

    def note_auth_failure(self, acct, message):
        acct.remember_error(message, auth=True)

    def note_success(self, acct, model=None):
        acct.note_success()
        if model and model not in acct.models:
            acct.models = list(dict.fromkeys(list(acct.models) + [model]))
            acct._save()

    def bind_session(self, session_key, uid):
        return None

    def set_proxy_slot(self, uid, slot):
        return self.get(uid) is not None


def pool_for(accounts_dir, trigger_auto=True):
    key = os.path.abspath(str(accounts_dir or "."))
    cfg = load_config(accounts_dir)
    with _POOLS_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            pool = PhanthyPool(accounts_dir, cfg)
            _POOLS[key] = pool
        else:
            pool.config = cfg
            pool.reload()
    return pool


def invalidate_pool(accounts_dir=None):
    with _POOLS_LOCK:
        if accounts_dir is None:
            _POOLS.clear()
        else:
            _POOLS.pop(os.path.abspath(str(accounts_dir)), None)


def account_count(accounts_dir):
    return len(load_auths(accounts_dir))


def _session_id(uid, session_key=""):
    material = (str(uid) + "\n" + str(session_key or "")).encode("utf-8")
    digest = hashlib.sha256(material).digest()
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    n = int.from_bytes(digest[:16], "big")
    out = []
    for _ in range(26):
        out.append(alphabet[n % len(alphabet)])
        n //= len(alphabet)
    return "ses_" + "".join(out)


def _next_utc8_midnight(now=None):
    now = time.time() if now is None else now
    shifted = int(now + 8 * 3600)
    return float((shifted // 86400 + 1) * 86400 - 8 * 3600)


def _model_spec_for(config, model):
    specs = _catalog_specs(config) if config else list(MODEL_SPECS)
    low = str(model or "").lower()
    for spec in specs:
        if str(spec.get("id") or "").lower() == low:
            return spec
    return None


def _requested_effort(payload):
    """0.2.21 的 effort 词表：none/off/disabled 不发 thinking，其余按约定归一。"""
    raw = payload.get("reasoning_effort")
    if raw is None or raw == "":
        reasoning = payload.get("reasoning")
        if isinstance(reasoning, dict):
            raw = reasoning.get("effort")
    if raw is None:
        return None
    low = str(raw).strip().lower()
    if not low or low in ("none", "off", "disabled"):
        return None
    if low in ("medium", "med"):
        return "medium"
    if low in ("xhigh", "extra_high"):
        return "xhigh"
    if low in ("low", "high", "max"):
        return low
    return "high"


def _chat_to_anthropic(payload, config=None):
    if not isinstance(payload, dict):
        raise PhanthyBadRequest("请求体必须是 JSON 对象")
    messages_in = payload.get("messages")
    if not isinstance(messages_in, list) or not messages_in:
        raise PhanthyBadRequest("messages 不能为空")
    system = []
    out = []
    for msg in messages_in:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        content = msg.get("content")
        if role in ("system", "developer"):
            if isinstance(content, str):
                system.append(content)
            elif isinstance(content, list):
                system.extend(str(p.get("text") or "") for p in content if isinstance(p, dict))
            continue
        if role == "tool":
            block = {"type": "tool_result", "tool_use_id": str(msg.get("tool_call_id") or ""),
                     "content": content if isinstance(content, (str, list)) else str(content or "")}
            if out and out[-1].get("role") == "user" and isinstance(out[-1].get("content"), list) \
                    and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in out[-1]["content"]):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        blocks = []
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    blocks.append({"type": "text", "text": str(part.get("text") or "")})
                elif isinstance(part, dict) and part.get("type") in ("image_url", "input_image"):
                    blocks.append({"type": "text", "text": "[image omitted]"})
        elif content is not None:
            blocks.append({"type": "text", "text": str(content)})
        if role == "assistant" and isinstance(msg.get("tool_calls"), list):
            for call in msg["tool_calls"]:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                blocks.append({"type": "tool_use", "id": str(call.get("id") or uuid.uuid4()),
                               "name": str(fn.get("name") or ""),
                               "input": args if isinstance(args, dict) else {}})
        if not blocks:
            blocks = [{"type": "text", "text": ""}]
        out.append({"role": role, "content": blocks})
    if not out:
        raise PhanthyBadRequest("messages 没有可用内容")
    for msg in out[-2:]:
        content = msg.get("content")
        if isinstance(content, list) and content and isinstance(content[-1], dict):
            content[-1].setdefault("cache_control", {"type": "ephemeral"})
    model = str(payload.get("model") or DEFAULT_MODEL)
    spec = _model_spec_for(config, model)
    limit = int(spec.get("maxTokens") or 0) if spec else 0
    if limit <= 0:
        limit = 128000
    request = {
        "model": model,
        "messages": out,
        "max_tokens": min(limit, 128000),
        "stream": True,
    }
    if system:
        sys_blocks = [{"type": "text", "text": p} for p in system if p]
        for block in sys_blocks[:2]:
            block["cache_control"] = {"type": "ephemeral"}
        if sys_blocks:
            request["system"] = sys_blocks
    for src, dst in (("temperature", "temperature"), ("top_p", "top_p"),
                     ("stop", "stop_sequences")):
        if payload.get(src) is not None:
            request[dst] = payload[src]
    tools = payload.get("tools")
    if isinstance(tools, list):
        converted = []
        for t in tools:
            fn = t.get("function") if isinstance(t, dict) and isinstance(t.get("function"), dict) else t
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            converted.append({"name": fn["name"], "description": str(fn.get("description") or ""),
                              "input_schema": fn.get("parameters") or {"type": "object", "properties": {}}})
        if converted:
            request["tools"] = converted
            choice = payload.get("tool_choice")
            if choice is None:
                request["tool_choice"] = {"type": "auto"}
            elif choice == "auto":
                request["tool_choice"] = {"type": "auto"}
            elif choice == "required":
                request["tool_choice"] = {"type": "any"}
            elif isinstance(choice, dict) and isinstance(choice.get("function"), dict):
                request["tool_choice"] = {"type": "tool",
                                          "name": str(choice["function"].get("name") or "")}
    effort = _requested_effort(payload)
    if effort is not None:
        request["thinking"] = {"type": "adaptive"}
        request["output_config"] = {"effort": effort}
    return request


class PhanthyStream(object):
    def __init__(self, raw, model, acct, pool):
        self.raw = raw
        self.model = model
        self.acct = acct
        self.pool = pool
        self._created = int(time.time())
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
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
        data = {"id": "chatcmpl-phanthy", "object": "chat.completion.chunk",
                "created": self._created, "model": self.model,
                "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}
        if usage is not None:
            data["usage"] = usage
        return ("data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode("utf-8")

    def __iter__(self):
        text = []
        usage_in = usage_out = 0
        cache_read = cache_write = billing_prompt = 0
        finish = "stop"
        tool_calls = []
        cur_tool = None
        try:
            for line in self.raw:
                if isinstance(line, bytes):
                    line = line.decode("utf-8", "replace")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except Exception:
                    continue
                typ = event.get("type")
                if typ == "message_start":
                    m = event.get("message") or {}
                    u = m.get("usage") or {}
                    usage_in = int(u.get("input_tokens") or 0)
                    cache_read = int(u.get("cache_read_input_tokens") or 0)
                    cache_write = int(u.get("cache_creation_input_tokens") or 0)
                elif typ == "content_block_start":
                    block = event.get("content_block") or {}
                    if block.get("type") == "tool_use":
                        cur_tool = {"index": len(tool_calls),
                                    "id": block.get("id") or ("call_" + secrets.token_hex(6)),
                                    "name": block.get("name") or "",
                                    "arguments": ""}
                        tool_calls.append(cur_tool)
                    elif block.get("type") == "thinking" and block.get("thinking"):
                        yield self._chunk({"role": "assistant",
                                           "reasoning_content": str(block["thinking"])})
                elif typ == "content_block_delta":
                    d = event.get("delta") or {}
                    if d.get("type") == "text_delta" and d.get("text"):
                        text.append(str(d["text"]))
                        yield self._chunk({"role": "assistant", "content": str(d["text"])})
                    elif d.get("type") == "thinking_delta" and d.get("thinking"):
                        yield self._chunk({"role": "assistant",
                                           "reasoning_content": str(d["thinking"])})
                    elif d.get("type") == "input_json_delta" and cur_tool is not None:
                        cur_tool["arguments"] += str(d.get("partial_json") or "")
                elif typ == "content_block_stop":
                    cur_tool = None
                elif typ == "message_delta":
                    d = event.get("delta") or {}
                    if d.get("stop_reason"):
                        finish = {"end_turn": "stop", "max_tokens": "length",
                                  "tool_use": "tool_calls", "stop_sequence": "stop",
                                  "refusal": "content_filter",
                                  "model_context_window_exceeded": "length"}.get(
                                      d["stop_reason"], "stop")
                    u = event.get("usage") or {}
                    if "input_tokens" in u:
                        usage_in = int(u.get("input_tokens") or 0)
                    usage_out = int(u.get("output_tokens") or usage_out or 0)
                    if "cache_read_input_tokens" in u:
                        cache_read = int(u.get("cache_read_input_tokens") or 0)
                    if "cache_creation_input_tokens" in u:
                        cache_write = int(u.get("cache_creation_input_tokens") or 0)
                    billing = (u.get("billing_usage") or {}).get("openai_usage") or {}
                    if billing.get("prompt_tokens") is not None:
                        billing_prompt = int(billing.get("prompt_tokens") or 0)
                    if not cache_read:
                        cache_read = int((billing.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                elif typ == "error" or isinstance(event.get("error"), dict):
                    err = event.get("error") or event
                    raise PhanthyUpstreamError(str(err.get("message") or err)[:300], 502)
        except Exception:
            raise
        if tool_calls:
            for tc in tool_calls:
                yield self._chunk({"role": "assistant", "tool_calls": [{
                    "index": tc["index"], "id": tc["id"], "type": "function",
                    "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"}}]})
            finish = "tool_calls"
        prompt_tokens = billing_prompt or (usage_in + cache_read + cache_write)
        usage = {"prompt_tokens": prompt_tokens, "completion_tokens": usage_out,
                 "total_tokens": prompt_tokens + usage_out}
        if cache_read > 0:
            usage.update({"cached_tokens": cache_read,
                          "cache_read_input_tokens": cache_read,
                          "prompt_cache_hit_tokens": cache_read,
                          "prompt_tokens_details": {"cached_tokens": cache_read}})
        if cache_write > 0:
            usage["prompt_cache_write_tokens"] = cache_write
        yield self._chunk({}, finish, usage)
        yield b"data: [DONE]\n\n"
        self.close()


def build_chat_body(payload, config=None):
    return _chat_to_anthropic(payload, config)


def _client_chat_once(acct, body, config, requested_model, session_key=""):
    body_string = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    raw = acct.request_chat(body_string, requested_model, session_key)
    return PhanthyStream(raw, requested_model, acct, acct.pool)


def open_chat(config, body, session_key=None, allowed_accounts=None):
    pool = pool_for(config["accounts_dir"])
    requested_model = str(body.get("model") or DEFAULT_MODEL)
    exclude = set()
    last_error = None
    wait_deadline = time.time() + float(config.get("busy_wait_seconds", 10.0))
    rounds = 0
    while rounds < max(3, len(pool.accounts) + 1):
        acct = pool.pick(model=requested_model, session_key=session_key,
                         exclude=exclude, allowed_accounts=allowed_accounts)
        if acct is None:
            remaining = wait_deadline - time.time()
            if remaining > 0.05:
                pool.wait_for_slot(min(remaining, 0.5))
                continue
            break
        if not pool.acquire(acct):
            continue
        rounds += 1
        try:
            stream = _client_chat_once(acct, body, config, requested_model, session_key or "")
            pool.note_success(acct, model=requested_model)
            return stream, acct, requested_model
        except PhanthyAuthError as exc:
            pool.release(acct)
            pool.note_auth_failure(acct, str(exc))
            exclude.add(acct.uid)
            last_error = exc
        except PhanthyBadRequest:
            pool.release(acct)
            raise
        except PhanthyUpstreamError as exc:
            pool.release(acct)
            # 400/404/422 是请求或模型级错误：不换号，避免把同一个坏请求
            # 在每个账号上重复打一遍。
            if exc.status in (400, 404, 422):
                raise
            if exc.status == 401:
                pool.note_auth_failure(acct, str(exc))
            elif exc.status in (402, 403, 429, 500, 502, 503, 504):
                acct.remember_error(str(exc), soft=True)
            exclude.add(acct.uid)
            last_error = exc
        except Exception:
            pool.release(acct)
            raise
    if last_error is not None:
        raise last_error
    raise PhanthyBusy("Phanthy 没有可用账号（未启用、冷却中、已被停用或并发已满）")


def _format_model_entry(spec, now=None):
    now = int(time.time()) if now is None else int(now)
    inputs = list(spec.get("input") or ["text"])
    vision = "image" in inputs
    efforts = list(spec.get("reasoningEfforts") or [])
    entry = {
        "id": spec["id"], "object": "model", "created": now, "owned_by": REALM,
        "provider": REALM, "name": spec.get("name") or spec["id"], "visible": True,
        "capabilities": {"vision": vision, "tool_calls": True, "reasoning": bool(efforts)},
        "supports_vision": vision, "supports_images": vision,
        "supports_reasoning": bool(efforts), "supports_tool_calls": True,
        "vision": vision, "multimodal": vision,
        "abilities": {"vision": vision, "functionCall": True, "function_call": True,
                      "reasoning": bool(efforts)},
        "input_modalities": inputs, "output_modalities": ["text"],
        "modalities": {"input": inputs, "output": ["text"]},
        "architecture": {"input_modalities": inputs, "output_modalities": ["text"],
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
    if spec.get("rate") is not None:
        entry["rate"] = spec["rate"]
    return entry


def model_entries(config):
    specs = _catalog_specs(config)
    now = int(time.time())
    return [_format_model_entry(spec, now) for spec in specs]


def models_meta(config):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    cache = _read_catalog_cache(directory)
    return {"source": "remote" if cache else "static",
            "fetched_at": int(cache.get("fetched_at") or time.time()) if cache else int(time.time()),
            "stale": False, "accounts": len(pool.accounts)}


def _catalog_cache_path(accounts_dir):
    return os.path.join(accounts_path(accounts_dir), CATALOG_FILE)


def _read_catalog_cache(accounts_dir):
    try:
        with open(_catalog_cache_path(accounts_dir), encoding="utf-8") as fh:
            data = json.load(fh)
        specs = data.get("specs") if isinstance(data, dict) else None
        if isinstance(specs, list) and specs:
            return data
    except Exception:
        pass
    return None


def _catalog_specs(config):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    cache = _read_catalog_cache(directory)
    if cache:
        return list(cache["specs"])
    return list(MODEL_SPECS)


def _normalize_catalog(body, now=None):
    if not isinstance(body, dict) or body.get("schema_version") != 1:
        return None
    raw_models = body.get("models")
    if not isinstance(raw_models, list):
        return None
    specs = []
    seen = set()
    for raw in raw_models:
        if not isinstance(raw, dict):
            continue
        mid = str(raw.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        ctx = 0
        for key in ("context_window", "context_window_tokens", "contextWindow"):
            try:
                n = int(raw.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if 16000 <= n <= 10000000:
                ctx = n
                break
        out_max = 0
        limits = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
        for source, key in ((limits, "max_output_tokens"), (limits, "output"),
                            (raw, "max_output_tokens"), (raw, "max_tokens"),
                            (raw, "maxTokens")):
            try:
                n = int(source.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if n > 0:
                out_max = n
                break
        caps = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}
        efforts = []
        raw_efforts = caps.get("reasoning_efforts") or raw.get("reasoning_efforts")
        if isinstance(raw_efforts, list):
            for value in raw_efforts:
                value = str(value).strip().lower()
                if value == "none":
                    value = "off"
                if value and value not in efforts:
                    efforts.append(value)
        else:
            if caps.get("effort") is True:
                efforts = ["low", "high"]
            if caps.get("max_effort") is True:
                efforts = ["low", "medium", "high", "xhigh", "max"]
        inputs = raw.get("input_modalities")
        if not isinstance(inputs, list) or not inputs:
            inputs = ["text"]
        spec = {"id": mid, "name": str(raw.get("label") or raw.get("alias") or mid),
                "contextWindow": ctx, "maxTokens": out_max,
                "input": [str(x) for x in inputs], "reasoningEfforts": efforts}
        pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
        try:
            input_credits = float(pricing.get("input_credits_per_million_tokens") or 0)
            if input_credits >= 0:
                spec["rate"] = round(input_credits / 3000.0, 2)
        except (TypeError, ValueError):
            pass
        specs.append(spec)
        seen.add(mid)
    if not specs:
        return None
    return {"fetched_at": now or time.time(), "specs": specs,
            "default_model": str(body.get("default_model") or "")}


def refresh_models(config):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    last = ""
    for acct in list(pool.accounts):
        if acct.disabled:
            continue
        try:
            token = acct.ensure_access_token(config)
            body = _request("GET", MODELS_PATH, token=token, data=True,
                            timeout=float(config.get("timeout_seconds", 30.0)))
            cache = _normalize_catalog(body)
            if not cache:
                last = "schema_version != 1 或目录为空"
                continue
            _atomic_write(_catalog_cache_path(config["accounts_dir"]), cache)
            return {"ok": True, "count": len(cache["specs"]), "source": "remote",
                    "default_model": cache.get("default_model") or ""}
        except PhanthyError as exc:
            last = str(exc)[:200]
    return {"ok": False, "count": len(_catalog_specs(config)), "source": "static",
            "error": last or "没有可用账号"}


def masked_config(accounts_dir):
    cfg = load_config(accounts_dir)
    pool = pool_for(accounts_dir, trigger_auto=False)
    out = {k: v for k, v in cfg.items() if k != "accounts_dir"}
    out["configured"] = bool(cfg["enabled"])
    out["accounts"] = len(pool.accounts)
    out["healthy"] = pool.stats().get("healthy", 0)
    return out


def overview(config, force=False):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    rows = []
    for acct in list(pool.accounts):
        rows.append({
            "uid": acct.uid, "name": acct.name, "email": acct.email,
            "disabled": bool(acct.manual_disabled), "healthy": acct.healthy(),
            "credits": acct.available_credits(), "last_error": acct.last_error,
            "cooldown_until": acct.cool_until, "models": len(acct.models),
            "group": acct.group, "note": acct.note, "weight": acct.weight,
            "checkin": acct.checkin, "next_checkin_at": acct.next_checkin_at,
        })
    return {"configured": configured_config(config), "enabled": config.get("enabled") is True,
            "accounts": rows, "count": len(rows), "stats": pool.stats(),
            "settings": {k: config[k] for k in DEFAULTS if k in config}}


def test(config):
    return {"ok": bool(config.get("enabled")), "configured": bool(config.get("enabled")),
            "accounts": len(pool_for(config["accounts_dir"], trigger_auto=False).accounts)}


def test_account(config, uid):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    acct = pool.get(uid)
    if not acct:
        raise PhanthyNotFound("Phanthy 账号不存在")
    acct.ensure_access_token(config, force=False)
    acct.ensure_device()
    return {"ok": True, "uid": acct.uid, "healthy": acct.healthy()}


def refresh_credits(config, uids=None):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    targets = pool.accounts if not uids else [a for a in pool.accounts if a.uid in set(uids)]
    out = []
    for acct in list(targets):
        try:
            acct.ensure_access_token(config)
            data = _request("GET", WALLET_PATH + "?limit=5", token=acct.ensure_access_token(config),
                            timeout=float(config.get("timeout_seconds", 30.0)), data=True)
            wallet = data.get("wallet") if isinstance(data, dict) else {}
            value = wallet.get("availablePoints") if isinstance(wallet, dict) else None
            if value is not None:
                try:
                    acct.auth["credit"] = float(value)
                    acct.auth["credit_at"] = time.time()
                except (TypeError, ValueError):
                    pass
            acct.auth["credit_detail"] = wallet if isinstance(wallet, dict) else {}
            acct._save()
            out.append({"uid": acct.uid, "ok": True, "credits": acct.available_credits()})
        except PhanthyError as exc:
            out.append({"uid": acct.uid, "ok": False, "error": str(exc)[:200]})
    return {"ok": all(x.get("ok") for x in out), "results": out}


def credit_detail(config, uid):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    acct = pool.get(uid)
    if not acct:
        raise PhanthyNotFound("Phanthy 账号不存在")
    return {"uid": acct.uid, "credits": acct.available_credits(),
            "detail": acct.auth.get("credit_detail") or {}}


def _checkin_one(acct, config, force_claim=True):
    acct.ensure_access_token(config)
    acct.ensure_device()
    token = acct.ensure_access_token(config)
    data = _request("GET", REWARDS_PATH + "?type=daily_login", token=token,
                    timeout=float(config.get("timeout_seconds", 30.0)), data=True)
    daily = data.get("daily") if isinstance(data, dict) else {}
    day = str((daily or {}).get("server_date") or time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600)))
    already = bool((daily or {}).get("claimed")) or str(acct.auth.get("checked_in") or "") == day
    result = {"uid": acct.uid, "ok": True, "day": day, "status": "done" if already else "pending",
              "credit": 0, "credit_verified": False, "checked_at": time.time()}
    if not already and force_claim and config.get("credits_auto_claim", True):
        before = None
        try:
            wallet = _request("GET", WALLET_PATH + "?limit=5", token=token,
                              timeout=float(config.get("timeout_seconds", 30.0)),
                              data=True)
            before = (wallet.get("wallet") or {}).get("availablePoints") \
                if isinstance(wallet, dict) else None
        except PhanthyError:
            before = None
        body = {}
        raw = json.dumps(body, separators=(",", ":"))
        key = "daily:%s:%s" % (acct.auth["installation_id"], day)
        hdr = {"authorization": "Bearer " + token, "content-type": "application/json",
               "accept": "application/json", "user-agent": DATA_UA,
               "x-phanthy-client-source": "desktop"}
        hdr.update(acct._signed_v1_headers("POST", CLAIM_PATH, raw, key))
        hdr["idempotency-key"] = key
        try:
            _request("POST", BASE + CLAIM_PATH, headers=hdr, raw_body=raw, timeout=30.0)
            result["status"] = "claimed"
            try:
                wallet = _request("GET", WALLET_PATH + "?limit=5", token=token,
                                  timeout=float(config.get("timeout_seconds", 30.0)),
                                  data=True)
                after = (wallet.get("wallet") or {}).get("availablePoints") \
                    if isinstance(wallet, dict) else None
                if before is not None and after is not None and float(after) >= float(before):
                    result["credit"] = round(float(after) - float(before), 4)
                    result["credit_verified"] = True
            except (PhanthyError, TypeError, ValueError):
                # 拿不到前后差就保守记已领取，不拿历史 daily.points 当今天到账。
                result["credit"] = 0
        except PhanthyConflict:
            result["status"] = "done"
    acct.auth["checked_in"] = day
    acct.checkin = result
    if result["status"] in ("claimed", "done"):
        acct.next_checkin_at = _next_utc8_midnight()
    acct._save()
    return result


def checkin_account(acct, config=None):
    return _checkin_one(acct, config or acct.pool.config)


def checkin(config, uid="", uids=None):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    targets = [a for a in pool.accounts if (not uid or a.uid == uid) and
               (not uids or a.uid in set(uids))]
    results = []
    for acct in targets:
        try:
            results.append(_checkin_one(acct, config))
        except PhanthyError as exc:
            results.append({"uid": acct.uid, "ok": False, "error": str(exc)[:200]})
    return {"ok": all(r.get("ok") for r in results), "results": results}


def run_due_checkins(accounts_dir):
    cfg = load_config(accounts_dir)
    if not cfg.get("enabled"):
        return []
    pool = pool_for(accounts_dir, trigger_auto=False)
    out = []
    for acct in list(pool.accounts):
        if acct.disabled or acct.checked_in_today():
            continue
        if acct.next_checkin_at and acct.next_checkin_at > time.time():
            continue
        try:
            out.append(_checkin_one(acct, cfg))
        except Exception as exc:
            out.append({"uid": acct.uid, "ok": False, "error": str(exc)[:200]})
    return out


def keepalive(config, uids=None):
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    for acct in list(pool.accounts):
        if uids and acct.uid not in set(uids):
            continue
        try:
            acct.ensure_access_token(config)
            acct.ensure_device()
        except Exception:
            pass
    return {"ok": True}


def _oauth_take(login_id):
    with _OAUTH_LOCK:
        now = time.time()
        for k in list(_OAUTH):
            if now - _OAUTH[k].get("created", now) > 900:
                _OAUTH.pop(k, None)
        key = str(login_id or "")
        if key in _OAUTH:
            return _OAUTH[key]
        for flow in _OAUTH.values():
            if flow.get("state") == key:
                return flow
        return None


def oauth_start(accounts_dir=None):
    verifier = _b64(secrets.token_bytes(48))
    challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
    state = _b64(secrets.token_bytes(24))
    login_id = _b64(secrets.token_bytes(18))
    params = urllib.parse.urlencode({
        "code": "true", "client_id": CLIENT_ID, "response_type": "code",
        "redirect_uri": CALLBACK, "scope": SCOPE, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state,
    })
    with _OAUTH_LOCK:
        _OAUTH[login_id] = {"created": time.time(), "state": state,
                            "verifier": verifier, "redirect_uri": CALLBACK,
                            "login_id": login_id}
    return {"ok": True, "login_id": login_id, "url": BASE + AUTHORIZE_PATH + "?" + params,
            "state": state}


def oauth_complete(config, payload):
    payload = payload if isinstance(payload, dict) else {}
    login_id = str(payload.get("login_id") or payload.get("state") or "").strip()
    raw_url = str(payload.get("callback") or payload.get("url") or payload.get("redirect_url") or "").strip()
    code = str(payload.get("code") or "").strip()
    state = str(payload.get("state") or "").strip()
    if raw_url:
        parsed = urllib.parse.urlparse(raw_url)
        qs = urllib.parse.parse_qs(parsed.query)
        code = code or (qs.get("code") or [""])[0]
        state = state or (qs.get("state") or [""])[0]
        if not login_id:
            login_id = state
    flow = _oauth_take(login_id) or _oauth_take(state)
    if not flow:
        raise PhanthyBadRequest("OAuth 登录已过期或无效，请重新生成授权链接")
    if state and state != flow["state"]:
        raise PhanthyBadRequest("OAuth 回跳 state 不匹配")
    if not code:
        raise PhanthyBadRequest("OAuth 回跳网址里没有 code")
    tokens = _token_call({
        "grant_type": "authorization_code", "client_id": CLIENT_ID,
        "code": code, "state": flow["state"], "code_verifier": flow["verifier"],
        "redirect_uri": flow["redirect_uri"],
    }, timeout=float(config.get("timeout_seconds", 30.0)))
    prof = _profile(tokens["access_token"], timeout=float(config.get("timeout_seconds", 30.0)))
    doc = _new_account_doc(tokens, prof)
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    old = pool.get(doc["uid"])
    if old:
        old.auth.update(doc)
        old.manual_disabled = False
        old.disabled = False
        old._save()
    else:
        save_auth(config["accounts_dir"], doc)
        invalidate_pool(config["accounts_dir"])
    with _OAUTH_LOCK:
        _OAUTH.pop(login_id, None)
        _OAUTH.pop(flow.get("login_id") or "", None)
        _OAUTH.pop(flow["state"], None)
        _OAUTH.pop(state, None)
    try:
        refresh_models(load_config(config["accounts_dir"]))
    except Exception:
        pass
    return {"ok": True, "uid": doc["uid"], "account": doc.get("name") or doc["uid"]}


def _extract_tokens(data):
    if not isinstance(data, dict):
        data = {}
    node = data.get("claudeAiOauth") if isinstance(data.get("claudeAiOauth"), dict) else data
    access = node.get("access_token") or node.get("accessToken") or node.get("access") or data.get("access_token")
    refresh = node.get("refresh_token") or node.get("refreshToken") or node.get("refresh") or data.get("refresh_token")
    return str(access or "").strip(), str(refresh or "").strip()


def import_credentials(config, payload):
    payload = payload if isinstance(payload, dict) else {}
    # 面板可能把 JSON 原文放在 text/json/content 字段
    for key in ("json", "text", "content", "credentials", "credential"):
        if isinstance(payload.get(key), str) and not payload.get("access_token"):
            try:
                payload = json.loads(payload[key])
            except Exception:
                raise PhanthyBadRequest("凭据 JSON 解析失败")
            break
    if isinstance(payload, dict) and isinstance(payload.get("claudeAiOauth"), dict):
        payload = payload["claudeAiOauth"]
    access, refresh = _extract_tokens(payload)
    if not access and not refresh:
        raise PhanthyBadRequest("需要 refresh_token 或 access_token")
    if refresh:
        tokens = _token_call({"grant_type": "refresh_token", "client_id": CLIENT_ID,
                              "refresh_token": refresh}, timeout=float(config.get("timeout_seconds", 30.0)))
    else:
        tokens = {"access_token": access, "refresh_token": "", "expires_at": time.time() + 1800}
    prof = _profile(tokens["access_token"], timeout=float(config.get("timeout_seconds", 30.0)))
    doc = _new_account_doc(tokens, prof, refresh_token=refresh)
    pool = pool_for(config["accounts_dir"], trigger_auto=False)
    old = pool.get(doc["uid"])
    if old:
        old.auth.update(doc); old.disabled = False; old.manual_disabled = False; old._save()
    else:
        save_auth(config["accounts_dir"], doc)
        invalidate_pool(config["accounts_dir"])
    try:
        refresh_models(load_config(config["accounts_dir"]))
    except Exception:
        pass
    return {"ok": True, "imported": 1, "errors": [], "uid": doc["uid"]}


def handle_admin(app, handler, path, payload):
    if not handler._panel_ok():
        return handler._error(401, "panel password required", "invalid_request_error")
    cfg = load_config(app.ACCOUNTS_DIR)
    payload = payload if isinstance(payload, dict) else {}
    pool = pool_for(app.ACCOUNTS_DIR, trigger_auto=False) if cfg.get("enabled") else None
    try:
        if path in ("/phanthy/overview", "/phanthy/accounts"):
            return handler._json(200, overview(cfg, force=True))
        if path == "/phanthy/test":
            return handler._json(200, test(cfg))
        if path == "/phanthy/oauth/start":
            return handler._json(200, oauth_start(app.ACCOUNTS_DIR))
        if path == "/phanthy/oauth/complete":
            return handler._json(200, oauth_complete(cfg, payload))
        if path == "/phanthy/accounts/import":
            return handler._json(200, import_credentials(cfg, payload))
        if path == "/phanthy/models/refresh":
            return handler._json(200, refresh_models(cfg))
        uid = str(payload.get("uid") or "").strip()
        if path == "/phanthy/credits/refresh":
            return handler._json(200, refresh_credits(cfg, payload.get("uids")))
        if path == "/phanthy/accounts/checkin":
            return handler._json(200, checkin(cfg, uid, payload.get("uids")))
        if path == "/phanthy/accounts/enable":
            p = pool_for(app.ACCOUNTS_DIR, trigger_auto=False)
            return handler._json(200, {"ok": p.enable(uid)})
        if path == "/phanthy/accounts/disable":
            p = pool_for(app.ACCOUNTS_DIR, trigger_auto=False)
            p.disable(uid)
            return handler._json(200, {"ok": True})
        if path == "/phanthy/accounts/delete":
            p = pool_for(app.ACCOUNTS_DIR, trigger_auto=False)
            return handler._json(200, {"ok": p.remove(uid)})
        if path == "/phanthy/accounts/test":
            return handler._json(200, test_account(cfg, uid))
        if path == "/phanthy/accounts/note":
            return handler._json(200, {"ok": pool.set_note(uid, payload.get("note"))})
        if path == "/phanthy/accounts/weight":
            return handler._json(200, {"ok": pool.set_weight(uid, payload.get("weight"))})
        if path == "/phanthy/accounts/disabled-models":
            return handler._json(200, {"ok": pool.set_disabled_models(uid, payload.get("models"))})
        if path == "/phanthy/accounts/clear-cooldown":
            return handler._json(200, {"ok": pool.clear_cooldown(uid)})
        if path == "/phanthy/accounts/proxy-slot":
            return handler._json(200, {"ok": pool.set_proxy_slot(uid, payload.get("slot_id"))})
        if path == "/phanthy/keepalive":
            return handler._json(200, keepalive(cfg, payload.get("uids")))
        return handler._error(404, "unknown phanthy endpoint", "invalid_request_error")
    except PhanthyNotFound as exc:
        return handler._error(404, str(exc), "invalid_request_error")
    except PhanthyBadRequest as exc:
        return handler._error(400, str(exc), "invalid_request_error")
    except PhanthyConflict as exc:
        return handler._error(409, str(exc), "invalid_request_error")
    except PhanthyError as exc:
        return handler._error(502, str(exc), "invalid_request_error")
