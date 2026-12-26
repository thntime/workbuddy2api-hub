# -*- coding: utf-8 -*-
"""QuWork 账号域：配置、凭据文件、账号池/选号、代理槽、余额/token、管理视图与导入。

结构评审 Step 4 自 wb_quwork 单文件按能力拆出；行为/文案/返回形状保持原样。
池/账号状态是整个包共享的单例（_POOLS / _LOCK 在本模块），facade 只
re-export 同一对象；聊天/奖励/登录模块通过本模块读写账号，不反向依赖。
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time

import wb_outlet_limits

from .errors import (
    QuWorkAuthError,
    QuWorkBadRequest,
    QuWorkBusy,
    QuWorkConflict,
    QuWorkError,
    QuWorkNotFound,
    QuWorkUnavailable,
    QuWorkUpstreamError,
)
from .transport import (
    CHAT_PATH,
    LLM_BASE,
    _DEFAULT_LLM_BASE,
    _configured,
    _expiry_ms,
    _jwt_expiry_ms,
    _jwt_uid,
    fetch_latest_token,
    fetch_self,
    fetch_usage_log,
    refresh_access_token,
)

REALM = "quwork"
NAME = "QuWork"
MAX_TOKEN_LENGTH = 8192
REFRESH_WINDOW_SECONDS = 3600.0
FALLBACK_TOKEN_TTL_MS = 2 * 3600 * 1000
CREDIT_SNAPSHOT_TTL = 6 * 3600.0
USAGE_PAGE_SIZE = 100
USAGE_TYPE_LABELS = {1: "充值", 2: "消费", 3: "管理", 4: "系统", 5: "错误", 6: "退款"}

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
    "refresh_skew_seconds": 3600.0,
    "hourly_limit": 0,
}


_LOCK = threading.RLock()
_POOLS = {}
_POOLS_LOCK = threading.RLock()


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
        "refresh_skew_seconds": _positive_float(
            raw.get("refresh_skew_seconds"), DEFAULTS["refresh_skew_seconds"], 60.0, 172800.0),
        "hourly_limit": _positive_int(
            raw.get("hourly_limit"), 0, 0, 50),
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

class QuWorkAccount(wb_outlet_limits.OutletGuardMixin):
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
        # 持久化字段兼容 snake_case（本模块写入）与 camelCase（其它出口/手工导入）。
        self.proxy_slot = str(
            auth.get("proxy_slot") or auth.get("proxySlot") or "").strip()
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
        from .chat import MODEL_IDS
        self.models = list(MODEL_IDS)
        self.note = ""
        self.group = ""
        self.weight = 1
        self.reserve_credits = None
        # 账号限额（wb_outlet_limits.apply_pool_limits 推送，不落盘）
        self.daily_token_limit = 0
        self.daily_tokens_today = None
        self.daily_credit_limit = 0
        self.daily_credits_today = None
        self.model_daily_token_limit = 0
        self.model_daily_tokens = None
        self.reserve_limit = 0
        self.free_models = frozenset()
        self.disabled_models = []
        self.tasks_enabled = True
        self.checkin = None
        self.next_checkin_at = 0.0
        self.recent_requests = []
        self._lock = threading.RLock()
        self._refresh_lock = threading.RLock()

    # ---- 基础属性 ----
    def chat_base_url(self):
        return _configured("LLM_BASE", _DEFAULT_LLM_BASE, globals())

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

    def reserve_hit(self):
        """余额已跌到/低于保留积分阈值时返回 True。

        阈值未设、<=0（= 不设保留线）或余额未知（还没成功刷新过）都不拦。
        """
        rc = self.reserve_credits
        if rc is None:
            rc = getattr(self, "reserve_limit", 0) or 0
        if rc <= 0:
            return False
        avail = self.available_credits()
        if avail is None:
            return False
        return avail <= rc

    def credit_snapshot_at(self):
        with self._lock:
            raw = self.auth.get("credit_at")
        if isinstance(raw, bool) or raw is None:
            return 0.0
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    def credit_exhausted(self, now=None):
        """已知零/负积分且快照不超过6小时：不健康，也不得被选中。"""
        avail = self.available_credits()
        if avail is None or avail > 0.0:
            return False
        at = self.credit_snapshot_at()
        now = time.time() if now is None else float(now)
        return at > 0.0 and now - at <= CREDIT_SNAPSHOT_TTL

    def healthy(self, now=None):
        now = time.time() if now is None else now
        if self.reserve_hit():
            # 到了保留线的号不参与选号（含会话粘性），等余额刷新回升或人工
            # 调整阈值后自动恢复，不需要重启。
            return False
        if self.credit_exhausted(now):
            return False
        if self.daily_limit_blocked():
            return False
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

    def mark_credit_exhausted(self, now=None):
        """上游明确判额度耗尽：写入零额度快照，6 小时过期后允许探活恢复。"""
        now = time.time() if now is None else float(now)
        with self._lock:
            self.auth["credit"] = 0.0
            self.auth["credit_at"] = now
            self.auth = save_auth(self.pool.accounts_dir, self.auth)
        try:
            self.pool.save_state()
        except Exception:
            pass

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
        from .chat import _MODEL_BY_LOWER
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
        now = time.time() if now is None else float(now)
        self.last_used = now
        self.recent_requests = [ts for ts in self.recent_requests if now - ts < 3600.0]
        self.recent_requests.append(now)

    def hourly_request_count(self, now=None):
        now = time.time() if now is None else float(now)
        self.recent_requests = [ts for ts in self.recent_requests if now - ts < 3600.0]
        return len(self.recent_requests)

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
            "proxy_slot": self.proxy_slot,
            "proxy": self.proxy,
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
            "reserve_hit": self.reserve_hit(),
            "credit_exhausted": self.credit_exhausted(now),
            "daily_token_limit": int(self.daily_token_limit or 0),
            "daily_tokens_today": self.daily_tokens_today,
            "daily_limit_blocked": self.daily_limit_blocked(),
            "daily_credit_limit": int(self.daily_credit_limit or 0),
            "daily_credits_today": (round(float(self.daily_credits_today), 2)
                                    if isinstance(self.daily_credits_today, (int, float))
                                    else None),
            "credit_limit_reached": self.credit_limit_reached(),
            "model_daily_token_limit": int(self.model_daily_token_limit or 0),
            "blocked_models": sorted(self.blocked_model_names()),
            "reserve_limit": int(self.reserve_limit or 0),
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
        # 手动权重 > 1 的账号共用的平滑加权轮询状态（uid -> 当前累计权重）。
        # 只有存在 weight>1 的候选时才用，权重全 1 时保持旧排序逐字节不变。
        self._manual_weights = {}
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
        # 加载完账号就按当前 proxy_slot 设置解析出运行时 proxy。
        self.apply_proxy_slots()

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
                "credits_remain": acct.available_credits(),
                "credits_at": acct.credit_snapshot_at(),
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
        total = healthy = disabled = cooling = relogin = reserved = exhausted = limited = 0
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
            elif acct.reserve_hit():
                # 到了保留积分线的号不健康、不参与选号；单列计数，保证
                # stats.healthy == 各号 healthy() 为 True 的数量。
                reserved += 1
            elif acct.credit_exhausted(now):
                exhausted += 1
            elif acct.daily_limit_blocked() or acct.credit_limit_reached():
                limited += 1
            else:
                healthy += 1
        return {"total": total, "healthy": healthy, "disabled": disabled,
                "cooling": cooling, "needs_relogin": relogin,
                "reserved": reserved, "exhausted": exhausted, "limited": limited}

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
                self.apply_proxy_slots()
                return existing
            saved = save_auth(self.accounts_dir, doc)
            acct = QuWorkAccount(saved, self)
            self.accounts.append(acct)
        self.save_state()
        self.apply_proxy_slots()
        try:
            import wb_settings
            wb_settings.add_account_to_rotation_keys(
                self.accounts_dir, acct.uid, REALM)
        except Exception:
            # 设置文件坏了不能反过来阻断一次有效登录/导入。
            pass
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
        try:
            import wb_settings
            wb_settings.remove_account_from_rotation_keys(
                self.accounts_dir, acct.uid)
        except Exception:
            pass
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

    def apply_proxy_slots(self, slots=None):
        """按当前代理槽设置重算每个账号的运行时 `proxy`。

        `proxy_slot` 是持久化的绑定；`proxy` 是派生值：绑定的槽存在且启用
        时取 slot.url，否则为空（直连）。与 wb_accounts.AccountPool.apply_proxy_slots
        同款，请求路径不需要再查设置。
        """
        if slots is None:
            try:
                import wb_settings
                slots = wb_settings.proxy_slots(self.accounts_dir)
            except Exception:
                slots = []
        by_id = {}
        for entry in (slots or []):
            if (isinstance(entry, dict) and entry.get("id")
                    and entry.get("enabled", True) is not False):
                by_id[str(entry["id"])] = str(entry.get("url") or "")
        with self._lock:
            accounts = list(self.accounts)
        for acct in accounts:
            acct.proxy = by_id.get(acct.proxy_slot or "", "")

    def _weighted_pick(self, weighted):
        """weight>1 的候选之间做平滑加权轮询（nginx SWRR 算法）。

        每轮每个候选的当前累计值 += 自己的 weight，取最大者；选中者再减去
        本轮总权重。长期选中次数严格按 weight 比例分配（如 2:3 即 4:6），
        不会像「永远选最大」那样让一个高权重号一直占满并发。状态按 uid 记在
        self._manual_weights，只保留本轮参与的候选（与
        wb_accounts._smooth_weighted_pick 相同的口径）。

        只有 weight>1 的候选进这一层；全部 weight=1 时不会调用它，pick 的
        旧排序（负载比例 → 余额档 → last_used → uid）原样保留。
        """
        with self._lock:
            keys = set(a.uid for a in weighted)
            state = {k: v for k, v in self._manual_weights.items() if k in keys}
            total = 0
            chosen = None
            for acct in weighted:
                weight = max(1, int(acct.weight or 1))
                state[acct.uid] = state.get(acct.uid, 0) + weight
                total += weight
                if chosen is None or state[acct.uid] > state[chosen.uid]:
                    chosen = acct
            if chosen is None:
                return None
            state[chosen.uid] -= total
            self._manual_weights = state
        return chosen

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
                    and not cand.model_guard_blocked(model)
                    and cand.active_concurrent < cand.max_concurrent
                    and (int(self.config.get("hourly_limit", 0) or 0) <= 0
                         or cand.hourly_request_count(now) < int(self.config.get("hourly_limit", 0) or 0))):
                sticky = cand
        if sticky is not None:
            return sticky
        candidates = [
            a for a in accounts
            if a.uid not in exclude
            and (allowed_accounts is None or a.uid in allowed_accounts)
            and a.healthy(now)
            and not a.reserve_hit()
            and a.active_concurrent < a.max_concurrent
            and a.model_usable(model, now)
            and not a.model_guard_blocked(model)
            and (int(self.config.get("hourly_limit", 0) or 0) <= 0
                 or a.hourly_request_count(now) < int(self.config.get("hourly_limit", 0) or 0))
        ]
        capable = [a for a in candidates if a.has_model(model)]
        pool = capable or candidates
        if not pool:
            return None
        # 手动权重 > 1 的号先接单（同层按权重比例 SWRR）；它们都不可用
        # （排除/冷却/并发已满/未到模型）时自然落回下面的旧排序。权重全 1
        # 时 weighted 为空，后面的排序与改动前完全一致。
        weighted = [a for a in pool if int(a.weight or 1) > 1]
        if weighted:
            picked = self._weighted_pick(weighted)
            if picked is not None:
                return picked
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
            acct.record_request()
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

    def busy_accounts(self, exclude=None, allowed_accounts=None, model=None):
        exclude = set(exclude or ())
        now = time.time()
        with self._lock:
            accounts = list(self.accounts)
        return [a for a in accounts
                if a.uid not in exclude
                and (allowed_accounts is None or a.uid in allowed_accounts)
                and a.healthy(now)
                and (model is None or not a.model_guard_blocked(model))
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
    # 配置/设置刷新后同步解析一次代理槽（新池在 load() 里已经做过）。
    pool.apply_proxy_slots()
    return pool


def invalidate_pool(accounts_dir=None):
    with _POOLS_LOCK:
        if accounts_dir is None:
            _POOLS.clear()
        else:
            _POOLS.pop(os.path.abspath(str(accounts_dir)), None)


def apply_proxy_slots(accounts_dir, slots=None):
    """供管理面（代理槽保存/订阅桥同步）调用：重算 QuWork 账号运行时 proxy。"""
    pool_for(accounts_dir, trigger_auto=False).apply_proxy_slots(slots)


def drop_missing_proxy_bindings(accounts_dir, slots):
    """把绑定到已删除槽的 QuWork 账号解绑；返回解绑数量。

    与 wb_raccoon.drop_missing_bindings 同口径：槽 id 不复用，但残留的失效
    绑定仍会让面板显示一个已不存在的槽，保存代理槽列表后顺手清掉。
    """
    valid = {str(entry.get("id")) for entry in (slots or [])
             if isinstance(entry, dict) and entry.get("id")}
    pool = pool_for(accounts_dir, trigger_auto=False)
    changed = 0
    for acct in list(pool.accounts):
        if acct.proxy_slot and acct.proxy_slot not in valid:
            with acct._lock:
                acct.proxy_slot = ""
                acct.auth.pop("proxy_slot", None)
                acct.auth.pop("proxySlot", None)
                acct.auth = save_auth(accounts_dir, acct.auth)
            changed += 1
    pool.apply_proxy_slots(slots)
    return changed


def set_proxy_slot(config, uid, slot_id):
    """POST /quwork/accounts/proxy-slot：绑定/解绑代理槽，持久化到 auth。

    slot_id 为空串 = 解绑；非空必须是 wb_settings.proxy_slots 里已存在的
    槽 id（未知 -> 400）。返回 {ok, uid, proxy_slot, proxy}。
    """
    import wb_settings

    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    uid = str(uid or "").strip()
    if not uid:
        raise QuWorkBadRequest("uid is required")
    pool = pool_for(directory, trigger_auto=False)
    acct = pool.get(uid)
    if acct is None:
        raise QuWorkNotFound("QuWork 账号不存在")
    slot_id = str(slot_id or "").strip()
    if slot_id:
        known = {str(entry.get("id") or "")
                 for entry in wb_settings.proxy_slots(directory)
                 if isinstance(entry, dict)}
        if slot_id not in known:
            raise QuWorkBadRequest("未知的代理槽：%s" % slot_id)
    with acct._lock:
        acct.proxy_slot = slot_id
        if slot_id:
            # 两套字段都写：本模块按 snake_case 读，其他出口/旧数据按
            # camelCase 读，重读都认。
            acct.auth["proxy_slot"] = slot_id
            acct.auth["proxySlot"] = slot_id
        else:
            acct.auth.pop("proxy_slot", None)
            acct.auth.pop("proxySlot", None)
        acct.auth = save_auth(directory, acct.auth)
    pool.apply_proxy_slots()
    return {"ok": True, "uid": acct.uid, "proxy_slot": acct.proxy_slot,
            "proxy": acct.proxy}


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
        skew = float(cfg.get("refresh_skew_seconds", REFRESH_WINDOW_SECONDS))
        if not force and not acct.expiring_soon(skew):
            return token
        try:
            new_token, expires_at, data = refresh_access_token(
                token, timeout=float(cfg.get("timeout_seconds", 30.0)),
                proxy=getattr(acct, "proxy", ""))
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
    key = fetch_latest_token(
        access, timeout=float(cfg.get("timeout_seconds", 30.0)),
        proxy=getattr(acct, "proxy", ""))
    acct.auth["llm_token"] = key
    acct.auth["llm_token_at"] = time.time()
    acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
    return key


def fetch_balance(acct, config=None, timeout=15.0):
    cfg = config or acct.pool.config
    proxy = getattr(acct, "proxy", "")
    token = ensure_access_token(acct, cfg)
    try:
        data = fetch_self(token, timeout=timeout, proxy=proxy)
    except QuWorkAuthError:
        token = ensure_access_token(acct, cfg, force=True)
        data = fetch_self(token, timeout=timeout, proxy=proxy)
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


def _normalize_usage(data, page=1, page_size=50, type_id=0):
    """把 /api/log/self/usage 的响应归一成前端可对账的积分流水。"""
    if not isinstance(data, dict):
        raise QuWorkUpstreamError("QuWork 使用明细返回的结构不是对象")
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        raise QuWorkUpstreamError("QuWork 使用明细缺少 items 列表")
    items = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        try:
            created = int(float(row.get("created_at") or 0))
            typ = int(row.get("type") or 0)
            amount = float(str(row.get("points")).strip())
        except (TypeError, ValueError):
            continue
        if created > 1000000000000:
            created //= 1000
        if amount != amount or amount in (float("inf"), float("-inf")):
            continue
        signed = amount
        if typ == 2 and amount > 0:
            signed = -amount
        elif typ in (1, 6) and amount < 0:
            signed = abs(amount)
        direction = "consume" if typ == 2 else ("grant" if typ in (1, 6) else "other")
        items.append({
            "id": row.get("id"),
            "created_at": created,
            "type": typ,
            "type_label": USAGE_TYPE_LABELS.get(typ, "其他"),
            "points": signed,
            "points_raw": str(row.get("points") or ""),
            "model_name": str(row.get("model_name") or ""),
            "direction": direction,
        })
    items.sort(key=lambda item: item["created_at"], reverse=True)
    return {
        "items": items,
        "type": _positive_int(type_id, 0, 0, 6),
        "page": _positive_int(page, 1, 1, 100000),
        "page_size": _positive_int(page_size, 50, 1, USAGE_PAGE_SIZE),
        "total": _positive_int(data.get("total"), len(items), 0, 1000000000),
        "has_more": bool(data.get("has_more")),
    }


def _usage_timestamp(value):
    if value in (None, ""):
        return None
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return None


def fetch_usage(acct, config=None, page=1, page_size=50, type_id=0,
                start_timestamp=None, end_timestamp=None):
    """读取一个 QuWork 账号的积分流水（只读；不改余额）。"""
    cfg = config or acct.pool.config
    page = _positive_int(page, 1, 1, 100000)
    page_size = _positive_int(page_size, 50, 1, USAGE_PAGE_SIZE)
    type_id = _positive_int(type_id, 0, 0, 6)
    proxy = getattr(acct, "proxy", "")
    token = ensure_access_token(acct, cfg)
    params = {"type": str(type_id), "page": str(page), "page_size": str(page_size)}
    start = _usage_timestamp(start_timestamp)
    end = _usage_timestamp(end_timestamp)
    if start is not None:
        params["start_timestamp"] = str(start)
    if end is not None:
        params["end_timestamp"] = str(end)
    try:
        raw = fetch_usage_log(token, params=params, timeout=15.0, proxy=proxy)
    except QuWorkAuthError:
        token = ensure_access_token(acct, cfg, force=True)
        raw = fetch_usage_log(token, params=params, timeout=15.0, proxy=proxy)
    out = _normalize_usage(raw, page=page, page_size=page_size, type_id=type_id)
    out["start_timestamp"] = start
    out["end_timestamp"] = end
    return out


def credit_detail(config, uid, refresh=False, page=1, page_size=50, type_id=0,
                  start_timestamp=None, end_timestamp=None):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    acct = pool.get(uid)
    if acct is None:
        raise QuWorkNotFound("QuWork 账号不存在")
    detail = acct.auth.get("credit_detail") or {}
    usage = acct.auth.get("usage_cache") or None
    usage_at = acct.auth.get("usage_at")
    if refresh:
        fetch_balance(acct, config)
        usage = fetch_usage(acct, config, page=page, page_size=page_size, type_id=type_id,
                            start_timestamp=start_timestamp, end_timestamp=end_timestamp)
        usage_at = time.time()
        if _positive_int(page, 1, 1, 100000) == 1 and _positive_int(type_id, 0, 0, 6) == 0:
            acct.auth["usage_cache"] = usage
            acct.auth["usage_at"] = usage_at
            try:
                acct.auth = save_auth(acct.pool.accounts_dir, acct.auth)
            except Exception:
                pass
    return {"ok": True, "uid": acct.uid, "nickname": acct.nickname,
            "channel": "quwork", "credits": acct.available_credits(),
            "detail": detail, "credit_at": acct.auth.get("credit_at"),
            "usage": usage, "usage_at": usage_at}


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


def test_account(config, uid, model=""):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    acct = pool.get(uid)
    if acct is None:
        raise QuWorkNotFound("QuWork 账号不存在")
    started = time.time()
    chosen = ""
    try:
        fetch_balance(acct, config)
        from .chat import MODEL_IDS, build_chat_body, open_chat
        import wb_account_probe as probe
        chosen = probe.choose_model(MODEL_IDS, model)
        if not chosen:
            return {"ok": False, "uid": acct.uid, "message": "账号没有可用测试模型"}
        if acct.credit_exhausted():
            return {"ok": False, "uid": acct.uid, "model": chosen,
                    "credits": acct.available_credits(),
                    "message": "额度已耗尽，未发起模型请求"}
        body = build_chat_body({
            "model": chosen, "stream": True, "max_tokens": 16,
            "reasoning_effort": "off",
            "messages": [{"role": "user", "content": "只回复OK"}],
        }, config)
        stream, acct, used = open_chat(config, body, allowed_accounts={uid})
        try:
            ok, reply, _done = probe.consume_stream(stream)
        finally:
            stream.close()
        if not ok:
            return {"ok": False, "uid": acct.uid, "model": used,
                    "elapsed_ms": int((time.time() - started) * 1000),
                    "message": "模型探活没有收到有效回复"}
        return {"ok": True, "message": "模型探活成功", "uid": acct.uid,
                "model": used, "reply": reply, "elapsed_ms": int((time.time() - started) * 1000),
                "credits": acct.available_credits()}
    except Exception as exc:
        return {"ok": False, "uid": getattr(acct, "uid", str(uid)),
                "model": chosen, "elapsed_ms": int((time.time() - started) * 1000),
                "message": str(exc)[:300]}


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
# 与其它模块对接的便利函数
# ---------------------------------------------------------------------------

def account_count(accounts_dir):
    try:
        return len(pool_for(accounts_dir, trigger_auto=False).accounts)
    except Exception:
        return 0
