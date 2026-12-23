"""Local-only provider snapshots for the standalone Go dispatcher."""
import time
from collections import Counter
from urllib.parse import urlsplit

import wb_pool_scope


def _safe(value):
    return isinstance(value, str) and value.strip() and value.isascii() and value.isprintable()


def _model(mid):
    # dispatch treats model entries as glob patterns, not literal IDs.
    return _safe(mid) and not any(c in mid for c in "*?[")


def _valid_url(raw, proxy=False):
    if not _safe(raw) or " " in raw or "\\" in raw:
        return False
    url = urlsplit(raw)
    if not url.hostname or url.fragment or url.port == 0:
        return False
    if proxy:
        return url.scheme in ("http", "https", "socks5", "socks5h")
    return (url.username is None and not url.query and
            (url.scheme == "https" or (url.scheme == "http" and
             url.hostname in ("127.0.0.1", "::1", "localhost"))))


def _row(a, realm, url, headers, models, expires, now):
    proxy = a.proxy or ""
    if not models or not _safe(a.uid) or not _valid_url(url):
        return
    if (a.proxy_slot and not proxy) or (proxy and not _valid_url(proxy, True)):
        return
    if expires and not now + 10 < expires < 2**63:
        return
    if any(not _safe(k) or not _safe(v) for k, v in headers.items()):
        return
    return dict(uid=("embeddings:" if realm == "embeddings" else "") + a.uid,
                realm=realm, url=url, headers=headers, proxy=proxy, enabled=True,
                priority=int(getattr(a, "priority", 0) or 0), expires=expires,
                models=list(dict.fromkeys(models)))


def _chat(mod, pool, a, realm, now):
    if (not a.healthy(now) or a.manual_disabled or
            a.active_concurrent >= a.max_concurrent):
        return
    expires = int(a.expires_at())
    if not expires:
        return
    codearts = realm == "codearts"
    seeds = mod.SEED_KNOWN_MODELS if codearts else mod.SEED_MODELS
    catalog = list(a.models)
    models = []
    for item in catalog or [{"id": mid} for mid in seeds]:
        mid = item.get("id")
        if not _model(mid) or not a.model_usable(mid, now):
            continue
        if codearts:
            if a.model_disabled(mid) or a.is_benefit(mid) or mid in mod.SEED_BENEFIT_MODELS:
                continue
        elif (item.get("is_image") or mod.is_image_model(mid) or
              (not pool.config.get("include_upstream_hidden", True) and
               not item.get("visible", True))):
            continue
        models.append(mid)
    if codearts:
        # Signing keys must never enter the upstream header map.
        cred = a.credential()
        signing = {k: cred[k] for k in ("access_key_id", "secret_access_key", "security_token")}
        if not all(map(_safe, signing.values())):
            return
        headers = mod._chat_headers(a, "", "", False)
        headers.pop("x-snap-traceid", None)
        if headers.get("x-auth-token") != signing["security_token"]:
            return
        row = _row(a, realm, mod.SNAP_HOST.rstrip("/") + mod.EP_CHAT,
                   headers, models, expires, now)
        if row:
            row["signing"] = signing
        return row

    # Raccoon has_model permits direct model requests before discovery.
    # SEED_MODELS is a display fallback, not the complete chat catalog.
    # dispatch only supports positive patterns, so never publish an sn-
    # pattern when it would re-enable a blocked member of that family.
    if not catalog and pool.config.get("include_upstream_hidden", True):
        restricted = (set(a.disabled_models) | set(a.active_model_cooldowns(now))
                      | set(a.model_unusable.copy()))
        if not any(mid.lower().startswith("sn-") and not a.model_usable(mid, now)
                   for mid in restricted):
            models.append("sn-?*")
    if a.session_capped() or not a.access_token():
        return
    headers = mod._auth_headers(a, pool.config)
    for k in [k for k in headers if str(k).lower() == "x-client-device-id"]:
        headers.pop(k, None)
    if headers.get("Authorization") != "Bearer " + a.access_token():
        return
    headers.update({"User-Agent": mod.USER_AGENT, "Cache-Control": "no-cache"})
    return _row(a, realm, mod.LLM_BASE + mod.EP_CHAT, headers, models, expires, now)


def _quwork_chat(mod, pool, a, now):
    """把 QuWork 账号发布给 Go dispatcher；模型目录是固定 12 项。

    Chat 用的是 ``llm_token``，不是网页登录态的 ``access_token``；access token
    只负责账号接口与续期，过期后仍可能用旧 llm_token 聊天。因此这里 expires=0，
    由磁盘上的 QuWork 状态（disabled / needs_relogin / cool_until）决定准入。
    """
    if (not a.healthy(now) or a.manual_disabled or
            a.active_concurrent >= a.max_concurrent):
        return
    token = a.llm_token()
    if not token or not _safe(token) or len(token) > 8192:
        return
    models = []
    for mid in mod.MODEL_IDS:
        if _model(mid) and a.model_usable(mid, now):
            models.append(mid)
    if not models:
        return
    headers = {
        "Authorization": "Bearer " + token,
        "User-Agent": mod.WEB_USER_AGENT,
        "X-QuWork-Chat-Env": mod.WEB_ENV,
        "X-QuWork-Chat-Version": mod.WEB_VERSION,
    }
    row = _row(a, "quwork", mod.LLM_BASE.rstrip("/") + mod.CHAT_PATH,
               headers, models, 0, now)
    if row:
        row["max_concurrent"] = max(1, min(50, int(a.max_concurrent or 2)))
        row["weight"] = max(1, min(100, int(getattr(a, "weight", 1) or 1)))
    return row


def _phanthy_signing(auth):
    """Project only the signing state Go needs; never publish the whole auth doc."""
    required = ("identity_seed", "device_seed", "inference_seed",
                "identity_public", "device_public", "inference_public",
                "installation_id", "account_scope")
    values = {key: str(auth.get(key) or "").strip() for key in required}
    if not all(_safe(value) for value in values.values()):
        return None

    def number(key):
        try:
            return str(int(float(auth.get(key) or 0)))
        except (TypeError, ValueError, OverflowError):
            return "0"

    out = dict(values)
    out.update({
        "registered_at": number("registered_at"),
        "inference_token": str(auth.get("inference_token") or "").strip(),
        "inference_expires_at": number("inference_expires_at"),
        "access_expires_at": number("expires_at"),
        "refresh_token": str(auth.get("refresh_token") or "").strip(),
    })
    return out


class _PhanthyRowView:
    """PhanthyAccount 没有 proxy 字段；只给 _row 提供它读取的发布属性。"""
    proxy = ""
    proxy_slot = ""

    def __init__(self, uid):
        self.uid = uid
        self.priority = 0


def _phanthy_chat(mod, pool, a, now):
    """Publish Phanthy 推理凭据给 Go；登录、签到、积分仍留 Python。"""
    if (not a.healthy(now) or a.manual_disabled or
            a.active_concurrent >= a.max_concurrent):
        return
    token = a.access_token()
    signing = _phanthy_signing(a.auth)
    if not token or not _safe(token) or len(token) > 8192 or not signing:
        return
    # Python's /v1/models?realm=phanthy lists the complete live catalog
    # (wb_phanthy.model_entries); auth["models"] defaults to the old 14-entry
    # MODEL_IDS and must not shrink the Go catalog back to that stale set.
    models = [spec["id"] for spec in mod._catalog_specs(pool.accounts_dir)
              if _model(spec.get("id"))]
    if not models:
        return
    headers = {"Authorization": "Bearer " + token}
    # Phanthy 没有 Python proxy/proxy_slot 字段；_row 只读取这两个发布属性。
    view = _PhanthyRowView(a.uid)
    view.priority = int(getattr(a, "priority", 0) or 0)
    row = _row(view, "phanthy", mod.BASE.rstrip("/") + mod.CHAT_PATH,
               headers, models, 0, now)
    if row:
        row["max_concurrent"] = max(1, min(50, int(a.max_concurrent or 2)))
        row["weight"] = max(1, min(100, int(getattr(a, "weight", 1) or 1)))
        row["signing"] = signing
    return row


def _embedding(p, a, model, scope, pinned, now):
    if pinned is not None and a.uid != pinned.uid:
        return
    if scope is not None and not wb_pool_scope.in_scope(a, scope):
        return
    if not a.ready(model=model, refresh=False) or not a.access_token:
        return
    expires = int(a.expires_at or 0)
    if not expires and not a.is_api_key:
        return
    headers = a.headers(purpose="chat", model=model)
    if headers.get("Authorization") != "Bearer " + a.access_token:
        return
    headers.update({"Content-Type": "application/json", "Accept": "application/json"})
    row = _row(a, "embeddings", a.chat_base_url().rstrip("/") + p.wb_embeddings.EMBEDDINGS_PATH,
               headers, [model], expires, now)
    if row:
        row["source_realm"] = a.realm
    return row


def accounts(p):
    """Never start background check-ins, discover models or refresh tokens."""
    now = time.time()
    texts = list(p.POOL.accounts)
    reserved = {a.uid for a in texts}
    rows = []
    for realm in ("codearts", "raccoon"):
        mod = getattr(p, "wb_" + realm)
        if not mod.configured(p.ACCOUNTS_DIR):
            continue
        pool = mod.pool_for(p.ACCOUNTS_DIR, trigger_auto=False)
        if not pool.config.get("enabled"):
            continue
        for a in list(pool.accounts):
            try:
                row = _chat(mod, pool, a, realm, now)
            except (ValueError, TypeError, KeyError, OverflowError):
                continue
            if row:
                rows.append(row)

    quwork = getattr(p, "wb_quwork", None)
    if quwork is not None and quwork.configured(p.ACCOUNTS_DIR):
        pool = quwork.pool_for(p.ACCOUNTS_DIR, trigger_auto=False)
        if pool.config.get("enabled"):
            for a in list(pool.accounts):
                try:
                    row = _quwork_chat(quwork, pool, a, now)
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
                if row:
                    rows.append(row)

    phanthy = getattr(p, "wb_phanthy", None)
    if phanthy is not None and phanthy.configured(p.ACCOUNTS_DIR):
        pool = phanthy.pool_for(p.ACCOUNTS_DIR, trigger_auto=False)
        if pool.config.get("enabled"):
            for a in list(pool.accounts):
                try:
                    row = _phanthy_chat(phanthy, pool, a, now)
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
                if row:
                    rows.append(row)

    cfg = p.wb_settings.embeddings_config(p.ACCOUNTS_DIR)
    if cfg["enabled"]:
        model, hint = p.wb_embeddings.strip_realm_prefix(cfg["model"])
        realms = (hint,) if hint else ("cn", "intl")
        # The current Go validator has a fixed ceiling of 256. Never
        # silently relax a stricter operator limit.
        if _model(model) and cfg["max_inputs"] >= 256:
            allowed = {r for r in realms if p.restriction_hold_remaining(r) <= 0}
            p.apply_daily_guards()
            p.apply_reserve_credits()
            scope, pinned = p._representative_text_scope(), p.pinned_account()
            for a in texts:
                if a.realm not in allowed:
                    continue
                try:
                    row = _embedding(p, a, model, scope, pinned, now)
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
                if row:
                    rows.append(row)

    # dispatch rejects an entire snapshot on duplicate IDs.
    counts = Counter(row["uid"] for row in rows)
    return [row for row in rows if row["uid"] not in reserved and counts[row["uid"]] == 1]
