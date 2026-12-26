# -*- coding: utf-8 -*-
"""三出口（CodeArts / 小浣熊 / QuWork）的账号限额落地。

主池（国际版 / 国内版）的护栏在 wb_accounts.AccountPool.apply_* 里；三个
出口各有自己的池和账号类。这里做两件事：

* 把 wb_settings 的五作用域限额值与按 (realm, uid) 分开的今日统计推到
  每个出口池的账号上；
* 给三个账号类提供同一套「今天是否被限额挡住」的判定（OutletGuardMixin）。

账号上的字段与主池同名，界面/测试都能按同一口径读：
daily_token_limit / daily_tokens_today / daily_credit_limit /
daily_credits_today / model_daily_token_limit / model_daily_tokens /
reserve_limit / free_models。
"""

import time

import wb_settings

OUTLET_REALMS = ("codearts", "raccoon", "quwork")
# 与 wb_usage_remaining.credits_is_free 同一口径：目录里明确标 0 才算免费，
# 缺价格 / 看不懂的价格一律按付费处理（保守）。
_FREE_CREDITS = ("x0.00", "x0", "0", "0.00")


def _realm_limit(values, realm):
    """One guard's value for an account's realm (same rule as the main pool)."""
    if isinstance(values, dict):
        value = values.get(realm)
        if value is None:
            value = values.get("global")
    else:
        value = values
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


class OutletGuardMixin(object):
    """账号级四条护栏的判定，三个出口账号共用。

    字段由 wb_outlet_limits.apply_pool_limits 推送；类属性只是给老对象 /
    测试桩的兜底，表示「没设过、不拦」。
    """

    daily_token_limit = 0
    daily_tokens_today = None
    daily_credit_limit = 0
    daily_credits_today = None
    model_daily_token_limit = 0
    model_daily_tokens = None
    reserve_limit = 0
    free_models = frozenset()

    def daily_limit_blocked(self):
        """True when today's counted token usage reached the daily limit."""
        try:
            limit = int(self.daily_token_limit or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0:
            return False
        used = self.daily_tokens_today
        if used is None:
            return False
        try:
            return int(used) >= limit
        except (TypeError, ValueError):
            return False

    def model_is_free(self, model):
        """True when the exit's own catalogue marks `model` as free."""
        if not model or not self.free_models:
            return False
        low = str(model).strip().lower()
        if not low:
            return False
        return any(str(entry).strip().lower() == low
                   for entry in self.free_models)

    def credit_limit_reached(self):
        """True when today's counted credit spend reached the daily limit."""
        try:
            limit = int(self.daily_credit_limit or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0:
            return False
        used = self.daily_credits_today
        if used is None:
            return False
        try:
            return float(used) >= limit
        except (TypeError, ValueError):
            return False

    def credit_limit_blocked(self, model=None):
        """At the credit cap only free models remain allowed."""
        if not model or self.model_is_free(model):
            return False
        return self.credit_limit_reached()

    def model_token_limit_blocked(self, model=None):
        """Only the named model is refused once its own daily cap is reached."""
        try:
            limit = int(self.model_daily_token_limit or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0 or not model:
            return False
        per = self.model_daily_tokens
        if not isinstance(per, dict):
            return False
        used = per.get(model)
        if used is None:
            return False
        try:
            return int(used) >= limit
        except (TypeError, ValueError):
            return False

    def blocked_model_names(self):
        per = self.model_daily_tokens
        if not isinstance(per, dict):
            return set()
        out = set()
        for mid in per:
            if self.model_token_limit_blocked(mid):
                out.add(mid)
        return out

    def model_guard_blocked(self, model=None):
        """模型级的护栏：每日积分限额（免费豁免）与按模型每日 Token 限额。"""
        return (self.credit_limit_blocked(model)
                or self.model_token_limit_blocked(model))

    def reserve_hit(self):
        """余额跌到「保留积分」线以下时暂停选号；余额未知不拦。

        小浣熊 / QuWork 另外还有账号级手工 reserve_credits（覆盖默认值），
        它们在子类里重写了这个方法。
        """
        limit = getattr(self, "reserve_limit", 0) or 0
        if limit <= 0:
            return False
        try:
            avail = self.available_credits()
        except Exception:
            return False
        if avail is None:
            return False
        try:
            return float(avail) <= float(limit)
        except (TypeError, ValueError):
            return False


def outlet_pool(accounts_dir, realm):
    """Return the singleton pool for one outlet (same object as request path)."""
    if realm == "codearts":
        import wb_codearts
        return wb_codearts.pool_for(accounts_dir, trigger_auto=False)
    if realm == "raccoon":
        import wb_raccoon
        return wb_raccoon.pool_for(accounts_dir, trigger_auto=False)
    if realm == "quwork":
        from wb_quwork import accounts as quwork_accounts
        return quwork_accounts.pool_for(accounts_dir, trigger_auto=False)
    raise KeyError(realm)


def _free_model_set(pool, realm):
    """Collect the free model ids from this exit's own catalogue."""
    if realm == "quwork":
        # QuWork 的目录没有 credits 标价：未知一律按付费（保守）。
        return frozenset()
    out = set()
    for acct in list(getattr(pool, "accounts", ()) or ()):
        for item in list(getattr(acct, "models", ()) or ()):
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            credits = str(item.get("credits") or "").strip().lower()
            if mid and credits in _FREE_CREDITS:
                out.add(mid.lower())
    return frozenset(out)


def _day_key(now=None):
    import wb_time
    return wb_time.day_key(time.time() if now is None else now)


def _observe_credit_spend(acct, realm, now=None):
    """小浣熊 / QuWork 的今日已耗积分：按余额快照的下降额累计。

    这两家的 usage 行没有 credit 字段，CodeArts 才有累计差结算。口径：
    每次 apply（请求前 / 保存设置）看一次账号当前余额：
      * 换日：今日已耗归零，seen 对齐当前余额；
      * 余额比上次低：差值就是这两次观察之间的消耗，累加；
      * 余额回升（签到、充值）：只抬 seen，不冲减已耗；
      * 余额未知（None）：不动，也不拦。
    误差：只在余额快照刷新后才有增量（不是逐请求精确记账）；两次观察之间
    的余额回升会抵掉之前的一部分下降。状态写在账号 auth 里，跨重启保留。
    """
    if realm not in ("raccoon", "quwork"):
        return None
    try:
        avail = acct.available_credits()
    except Exception:
        return None
    if avail is None:
        return None
    auth = getattr(acct, "auth", None)
    if not isinstance(auth, dict):
        return None
    try:
        avail = float(avail)
    except (TypeError, ValueError):
        return None
    day = _day_key(now)
    if str(auth.get("credit_spent_day") or "") != day:
        auth["credit_spent_day"] = day
        auth["credit_spent_today"] = 0.0
        auth["credit_spent_seen"] = avail
        return 0.0
    spent = auth.get("credit_spent_today") or 0.0
    seen = auth.get("credit_spent_seen")
    try:
        spent = float(spent)
    except (TypeError, ValueError):
        spent = 0.0
    try:
        seen = float(seen)
    except (TypeError, ValueError):
        seen = avail
    changed = False
    if avail < seen:
        spent += seen - avail
        changed = True
    if avail != seen:
        auth["credit_spent_seen"] = avail
        changed = True
    if changed:
        auth["credit_spent_today"] = round(spent, 6)
        _persist_auth(acct)
    return spent


def _persist_auth(acct):
    """把余额口径的累计写回账号文件（只在数值变化时调用）。"""
    pool = getattr(acct, "pool", None)
    directory = getattr(pool, "accounts_dir", None)
    if not directory:
        return
    try:
        if acct.realm == "raccoon":
            import wb_raccoon
            acct.auth = wb_raccoon.save_auth(directory, acct.auth)
        elif acct.realm == "quwork":
            from wb_quwork import accounts as quwork_accounts
            acct.auth = quwork_accounts.save_auth(directory, acct.auth)
    except Exception:
        pass


def apply_pool_limits(pool, realm, guards, stats=None, now=None):
    """Push the resolved limits and today's counts into one outlet pool.

    `guards` is the dict returned by wb_settings.limit_values_many(...) for
    the four guard keys. `stats` is wb_usage_performance.daily_usage_stats()
    (None means the usage log could not be read: keep the previous counts,
    same as the main pool, and never turn unknown into 0).
    """
    accounts = list(getattr(pool, "accounts", ()) or ())
    if not accounts:
        return 0
    token_limit = _realm_limit(guards.get("daily_token_limit"), realm)
    credit_limit = _realm_limit(guards.get("daily_credit_limit"), realm)
    model_limit = _realm_limit(guards.get("model_daily_token_limit"), realm)
    reserve_limit = _realm_limit(guards.get("reserve_credits"), realm)
    tokens = (stats or {}).get("rtokens") or {}
    credits = (stats or {}).get("rcredits") or {}
    models = (stats or {}).get("rmodels") or {}
    free = _free_model_set(pool, realm)

    def _apply():
        for acct in accounts:
            acct.daily_token_limit = token_limit
            acct.daily_credit_limit = credit_limit
            acct.model_daily_token_limit = model_limit
            acct.reserve_limit = reserve_limit
            acct.free_models = free
            key = (realm, str(getattr(acct, "uid", "")))
            if stats is not None:
                try:
                    acct.daily_tokens_today = int(tokens.get(key, 0) or 0)
                except (TypeError, ValueError):
                    acct.daily_tokens_today = None
                try:
                    acct.daily_credits_today = float(credits.get(key, 0) or 0)
                except (TypeError, ValueError):
                    acct.daily_credits_today = None
                per = models.get(key)
                acct.model_daily_tokens = (
                    {str(k): int(v) for k, v in per.items()}
                    if isinstance(per, dict) else {})
            if realm in ("raccoon", "quwork"):
                spent = _observe_credit_spend(acct, realm, now=now)
                if spent is not None:
                    try:
                        old = float(acct.daily_credits_today or 0.0)
                    except (TypeError, ValueError):
                        old = 0.0
                    acct.daily_credits_today = max(old, float(spent))

    lock = getattr(pool, "_lock", None)
    if lock is not None:
        with lock:
            _apply()
    else:
        _apply()
    return len(accounts)


def apply_all(accounts_dir, guards, stats=None, now=None):
    """Apply the same limits to all three outlet pools; returns account count."""
    total = 0
    for realm in OUTLET_REALMS:
        try:
            pool = outlet_pool(accounts_dir, realm)
        except Exception:
            continue
        try:
            total += apply_pool_limits(pool, realm, guards, stats=stats, now=now)
        except Exception:
            continue
    return total


def guard_reason(acct, model=None):
    """Short reason code for an account blocked by a local limit, or ''."""
    try:
        if acct.daily_limit_blocked():
            return "daily_token_limit"
        if acct.reserve_hit():
            return "reserve_credits"
        if acct.credit_limit_blocked(model):
            return "daily_credit_limit"
        if acct.model_token_limit_blocked(model):
            return "model_daily_token_limit"
    except Exception:
        return ""
    return ""


REASON_LABELS = {
    "daily_token_limit": "每日 Token 限额",
    "daily_credit_limit": "每日积分限额",
    "model_daily_token_limit": "按模型每日 Token 限额",
    "reserve_credits": "保留积分",
}
