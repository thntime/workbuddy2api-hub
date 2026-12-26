# -*- coding: utf-8 -*-
"""三出口（CodeArts / 小浣熊 / QuWork）的账号限额联动。

钉住几件事：
* 五作用域存取：global / intl / cn / codearts / raccoon / quwork；临期偏好
  不接受三出口作用域（只有 global/intl/cn）。
* 今日统计按 (realm, uid) 分开，不能把主池同 uid 的用量算到三出口账号上。
* 四条护栏在三个账号类上的判定：每日 Token、每日积分（免费豁免）、按模型
  每日 Token、保留积分；未知计数不拦。
* apply_pool_limits 把值推到账号上；清零立即恢复；跨日恢复。
* 小浣熊 / QuWork 的每日已耗积分来自余额快照的下降额（usage 行没有 credit）。
* 手工 reserve_credits 非空时优先于新设置的默认值。
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))
_TMP = tempfile.mkdtemp(prefix="wb-outlet-limits-")
os.environ["ACCOUNTS_DIR"] = os.path.join(_TMP, "accounts")
os.environ["WB_PROXY_USAGE_DIR"] = _TMP
os.makedirs(os.environ["ACCOUNTS_DIR"], exist_ok=True)

import wb_settings
import wb_outlet_limits
import wb_codearts
import wb_raccoon
from wb_quwork import accounts as quwork_accounts
import wb_proxy as P

KEYS = ("daily_token_limit", "daily_credit_limit",
        "model_daily_token_limit", "reserve_credits")


def _guards(directory):
    return wb_settings.limit_values_many(directory, KEYS)


def _stats(tokens=None, credits=None, models=None):
    return {"rtokens": tokens or {}, "rcredits": credits or {},
            "rmodels": models or {}}


class _StubPool(object):
    def __init__(self, directory):
        self.accounts = []
        self._lock = threading.RLock()
        self.accounts_dir = directory
        self.config = {"max_concurrent": 1}


def _reset_daily_cache():
    with P._daily_usage_lock:
        P._daily_usage.update({"day": "", "totals": None, "credits": None,
                               "models": None, "keytokens": None, "requests": None,
                               "ok_tokens": None, "cached": None,
                               "rtokens": None, "rcredits": None, "rmodels": None,
                               "offset": 0, "at": 0.0, "key": None, "tail": None})


class OutletLimitStorageTests(unittest.TestCase):
    def test_five_scopes_roundtrip_and_inherit(self):
        with tempfile.TemporaryDirectory(prefix="outlet-set-") as d:
            wb_settings.set_limit(d, "daily_token_limit", "global", 100)
            wb_settings.set_limit(d, "daily_token_limit", "codearts", 7)
            wb_settings.set_limit(d, "daily_token_limit", "quwork", 0)
            values = wb_settings.limit_values(d, "daily_token_limit")
            self.assertEqual(values, {"global": 100, "intl": 100, "cn": 100,
                                      "codearts": 7, "raccoon": 100, "quwork": 0})
            # 留空继承 global；0 是显式关闭，两者不是一回事。
            self.assertEqual(wb_settings.daily_token_limit(d, "raccoon"), 100)
            self.assertEqual(wb_settings.daily_token_limit(d, "quwork"), 0)
            wb_settings.set_limit(d, "daily_token_limit", "codearts", None)
            self.assertEqual(wb_settings.daily_token_limit(d, "codearts"), 100)

    def test_old_file_without_new_keys_reads_as_inherit(self):
        with tempfile.TemporaryDirectory(prefix="outlet-old-") as d:
            wb_settings.save(d, {"limits": {
                "daily_token_limit": {"global": 50, "intl": 3, "cn": None}}})
            snapshot = wb_settings.limits_snapshot(d)
            self.assertEqual(snapshot["daily_token_limit"]["codearts"], None)
            self.assertEqual(snapshot["daily_token_limit"]["raccoon"], None)
            self.assertEqual(snapshot["daily_token_limit"]["quwork"], None)
            self.assertEqual(wb_settings.limit_values(d, "daily_token_limit")["codearts"], 50)

    def test_preference_guards_reject_outlet_scopes(self):
        with tempfile.TemporaryDirectory(prefix="outlet-pref-") as d:
            for key in ("expiring_window_days", "expiring_share_cap"):
                for realm in ("codearts", "raccoon", "quwork"):
                    with self.assertRaises(ValueError):
                        wb_settings.set_limit(d, key, realm, 3)
            snapshot = wb_settings.limits_snapshot(d)
            self.assertIsNone(snapshot["expiring_window_days"]["codearts"])
            self.assertIsNone(snapshot["expiring_share_cap"]["quwork"])

    def test_credit_guard_scopes_stay_two_realms(self):
        # LIMIT_SCOPES 扩到五出口，不能顺手把 credit_guard 也扩了。
        with tempfile.TemporaryDirectory(prefix="outlet-cg-") as d:
            with self.assertRaises(ValueError):
                wb_settings.validate_credit_guard(
                    {"global": {"new_session": 0, "precheck": False,
                                "fallback": 0, "stale_hours": 0},
                     "codearts": {"new_session": 0, "precheck": False,
                                  "fallback": 0, "stale_hours": 0}})
            self.assertEqual(set(wb_settings.credit_guard_config(d)),
                             {"global", "intl", "cn"})


class OutletRealmStatsTests(unittest.TestCase):
    def setUp(self):
        _reset_daily_cache()

    def test_realm_usage_is_separated_from_the_legacy_uid_fold(self):
        midnight = P._local_midnight()
        rows = [
            {"at": midnight + 60, "account": "shared", "realm": "intl",
             "model": "m1", "total_tokens": 20, "credit": 0.5,
             "outcome": "completed"},
            {"at": midnight + 120, "account": "shared", "realm": "codearts",
             "model": "m2", "total_tokens": 30, "credit": 1.5,
             "outcome": "completed"},
            {"at": midnight + 180, "account": "ca-2", "realm": "codearts",
             "model": "m2", "total_tokens": 5, "credit": 0.25,
             "outcome": "completed"},
        ]
        with io.open(P.USAGE_LOG, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        stats = P.daily_usage_stats(ttl=0)
        self.assertEqual(stats["tokens"]["shared"], 50)  # legacy uid fold unchanged
        self.assertEqual(stats["rtokens"][("intl", "shared")], 20)
        self.assertEqual(stats["rtokens"][("codearts", "shared")], 30)
        self.assertEqual(stats["rtokens"][("codearts", "ca-2")], 5)
        self.assertEqual(stats["rcredits"][("codearts", "shared")], 1.5)
        self.assertEqual(stats["rmodels"][("codearts", "shared")], {"m2": 30})
        self.assertNotIn(("raccoon", "shared"), stats["rtokens"])


class OutletGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-outlet-guard-")
        self.accounts = os.path.join(self.tmp, "accounts")
        os.makedirs(self.accounts, exist_ok=True)
        self.pool = _StubPool(self.accounts)

    def _codearts(self, uid="ca1", credits=100.0):
        acct = wb_codearts.CodeArtsAccount({"user_id": uid}, self.pool)
        acct._credit_remain = credits
        acct.models = [{"id": "free-x", "credits": "x0.00"},
                       {"id": "paid-y", "credits": "x1"}]
        self.pool.accounts.append(acct)
        return acct

    def _real_codearts_pool(self):
        pool = wb_codearts.CodeArtsPool(self.accounts, {"max_concurrent": 1})
        accts = []
        for uid in ("a", "b"):
            acct = wb_codearts.CodeArtsAccount({"user_id": uid}, pool)
            acct._credit_remain = 100.0
            acct.models = [{"id": "free-x", "credits": "x0.00"},
                           {"id": "paid-y", "credits": "x1"}]
            accts.append(acct)
        pool.accounts = accts
        return pool, accts

    def test_daily_token_limit_parks_only_the_blocked_account(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g1-") as d:
            wb_settings.set_limit(d, "daily_token_limit", "codearts", 100)
            pool, (a, b) = self._real_codearts_pool()
            wb_outlet_limits.apply_pool_limits(
                pool, "codearts", _guards(d),
                stats=_stats(tokens={("codearts", "a"): 100}))
            self.assertEqual((a.daily_token_limit, b.daily_token_limit), (100, 100))
            self.assertEqual(a.daily_tokens_today, 100)
            self.assertEqual(b.daily_tokens_today, 0)
            self.assertTrue(a.daily_limit_blocked())
            self.assertFalse(a.healthy())
            self.assertTrue(b.healthy())
            self.assertEqual(pool.pick("paid-y").uid, "b")
            self.assertEqual(pool.stats()["healthy"], 1)
            self.assertEqual(pool.stats()["limited"], 1)

    def test_clearing_and_new_day_restore_the_account(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g2-") as d:
            wb_settings.set_limit(d, "daily_token_limit", "codearts", 100)
            a = self._codearts("a")
            wb_outlet_limits.apply_pool_limits(
                self.pool, "codearts", _guards(d),
                stats=_stats(tokens={("codearts", "a"): 100}))
            self.assertFalse(a.healthy())
            # 跨过本地 0 点：新一天的统计里没有它，计数归零，自动恢复。
            wb_outlet_limits.apply_pool_limits(
                self.pool, "codearts", _guards(d), stats=_stats())
            self.assertEqual(a.daily_tokens_today, 0)
            self.assertTrue(a.healthy())
            # 再把额度调回 0（关闭）：即使旧计数还在，也不拦。
            wb_settings.set_limit(d, "daily_token_limit", "codearts", 0)
            wb_outlet_limits.apply_pool_limits(
                self.pool, "codearts", _guards(d),
                stats=_stats(tokens={("codearts", "a"): 999}))
            self.assertEqual(a.daily_token_limit, 0)
            self.assertTrue(a.healthy())

    def test_model_limit_blocks_only_that_model(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g3-") as d:
            wb_settings.set_limit(d, "model_daily_token_limit", "codearts", 10)
            pool, (a, _b) = self._real_codearts_pool()
            wb_outlet_limits.apply_pool_limits(
                pool, "codearts", _guards(d),
                stats=_stats(models={("codearts", "a"): {"paid-y": 10}}))
            self.assertTrue(a.model_token_limit_blocked("paid-y"))
            self.assertFalse(a.model_token_limit_blocked("free-x"))
            self.assertTrue(a.model_guard_blocked("paid-y"))
            self.assertFalse(a.model_guard_blocked("free-x"))
            self.assertFalse(a.daily_limit_blocked())
            self.assertEqual(pool.pick("paid-y").uid, "b")
            self.assertEqual(pool.pick("free-x").uid, "a")

    def test_credit_limit_exempts_only_catalog_free_models(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g4-") as d:
            wb_settings.set_limit(d, "daily_credit_limit", "codearts", 10)
            pool, (a, _b) = self._real_codearts_pool()
            wb_outlet_limits.apply_pool_limits(
                pool, "codearts", _guards(d),
                stats=_stats(credits={("codearts", "a"): 10.0}))
            self.assertTrue(a.credit_limit_reached())
            self.assertTrue(a.credit_limit_blocked("paid-y"))
            self.assertFalse(a.credit_limit_blocked("free-x"))
            self.assertIn("free-x", a.free_models)
            self.assertEqual(pool.pick("paid-y").uid, "b")
            self.assertEqual(pool.pick("free-x").uid, "a")

    def test_unknown_usage_never_blocks(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g5-") as d:
            wb_settings.set_limit(d, "daily_token_limit", "codearts", 100)
            wb_settings.set_limit(d, "daily_credit_limit", "codearts", 1)
            wb_settings.set_limit(d, "reserve_credits", "codearts", 50)
            a = self._codearts("a", credits=None)
            # stats=None = 日志读不到：计数保持未知（None），不拦。
            wb_outlet_limits.apply_pool_limits(
                self.pool, "codearts", _guards(d), stats=None)
            self.assertIsNone(a.daily_tokens_today)
            self.assertIsNone(a.daily_credits_today)
            self.assertFalse(a.daily_limit_blocked())
            self.assertFalse(a.credit_limit_reached())
            self.assertFalse(a.reserve_hit())
            self.assertTrue(a.healthy())

    def test_reserve_threshold_and_manual_override(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g6-") as d:
            wb_settings.set_limit(d, "reserve_credits", "codearts", 5)
            a = self._codearts("a", credits=5.0)
            wb_outlet_limits.apply_pool_limits(self.pool, "codearts", _guards(d), stats=_stats())
            self.assertEqual(a.reserve_limit, 5)
            self.assertTrue(a.reserve_hit())
            self.assertFalse(a.healthy())
            a._credit_remain = 5.01
            self.assertFalse(a.reserve_hit())

        # 小浣熊 / QuWork 的账号级手工值优先；None 才回落到新设置默认。
        for realm, cls in (("raccoon", wb_raccoon.RaccoonAccount),
                           ("quwork", quwork_accounts.QuWorkAccount)):
            with tempfile.TemporaryDirectory(prefix="outlet-g7-") as d:
                wb_settings.set_limit(d, "reserve_credits", realm, 5)
                auth = {"uid": realm + "-1", "credit": 10.0}
                acct = cls(auth, self.pool)
                self.pool.accounts = [acct]
                self.pool.accounts_dir = d
                wb_outlet_limits.apply_pool_limits(self.pool, realm, _guards(d), stats=_stats())
                self.assertEqual(acct.reserve_limit, 5)
                self.assertFalse(acct.reserve_hit())      # 10 > 5
                acct.reserve_credits = 20                  # 手工值更高：优先
                self.assertTrue(acct.reserve_hit())
                acct.reserve_credits = 0                   # 手工 0 = 显式关闭
                self.assertFalse(acct.reserve_hit())
                acct.reserve_credits = None                # 回落新设置
                self.assertFalse(acct.reserve_hit())

    def test_codearts_manual_reserve_override(self):
        with tempfile.TemporaryDirectory(prefix="outlet-g6ca-") as d:
            wb_settings.set_limit(d, "reserve_credits", "codearts", 5)
            acct = self._codearts("ca-manual", credits=10.0)
            wb_outlet_limits.apply_pool_limits(self.pool, "codearts", _guards(d), stats=_stats())
            self.assertEqual(acct.reserve_limit, 5)
            self.assertFalse(acct.reserve_hit())   # 10 > 5，继承值未触发
            acct.reserve_credits = 20               # 单账号覆盖更高：优先
            self.assertTrue(acct.reserve_hit())
            self.assertFalse(acct.healthy())
            acct.reserve_credits = 0                # 显式 0 = 关闭保留
            self.assertFalse(acct.reserve_hit())
            acct.reserve_credits = None             # 留空回落设置 5
            self.assertFalse(acct.reserve_hit())
            acct._credit_remain = 5.0
            self.assertTrue(acct.reserve_hit())

    def test_raccoon_quwork_credit_spend_from_balance_drop(self):
        for realm, cls in (("raccoon", wb_raccoon.RaccoonAccount),
                           ("quwork", quwork_accounts.QuWorkAccount)):
            with tempfile.TemporaryDirectory(prefix="outlet-g8-") as d:
                wb_settings.set_limit(d, "daily_credit_limit", realm, 10)
                acct = cls({"uid": realm + "-1", "credit": 100.0}, self.pool)
                self.pool.accounts = [acct]
                self.pool.accounts_dir = d
                wb_outlet_limits.apply_pool_limits(self.pool, realm, _guards(d), stats=_stats())
                self.assertEqual(acct.daily_credits_today, 0.0)
                acct.auth["credit"] = 89.0
                wb_outlet_limits.apply_pool_limits(self.pool, realm, _guards(d), stats=_stats())
                self.assertEqual(acct.daily_credits_today, 11.0)
                self.assertTrue(acct.credit_limit_reached())
                self.assertTrue(acct.credit_limit_blocked("paid-y"))
                # 余额回升（签到/充值）不冲减已耗，只抬 seen。
                acct.auth["credit"] = 120.0
                wb_outlet_limits.apply_pool_limits(self.pool, realm, _guards(d), stats=_stats())
                self.assertEqual(acct.daily_credits_today, 11.0)
                # 跨日：归零，重新计。
                wb_outlet_limits.apply_pool_limits(
                    self.pool, realm, _guards(d), stats=_stats(),
                    now=time.time() + 2 * 86400)
                self.assertEqual(acct.daily_credits_today, 0.0)
                self.assertFalse(acct.credit_limit_reached())



class ApplyOutletGuardsTests(unittest.TestCase):
    def setUp(self):
        _reset_daily_cache()

    def test_apply_outlet_guards_pushes_and_clears(self):
        pool = wb_codearts.pool_for(P.ACCOUNTS_DIR, trigger_auto=False)
        acct = wb_codearts.CodeArtsAccount({"user_id": "ca-apply"}, pool)
        acct._credit_remain = 100.0
        acct.models = [{"id": "m", "credits": "x1"}]
        old_accounts = list(pool.accounts)
        pool.accounts = [acct]
        try:
            wb_settings.set_limit(P.ACCOUNTS_DIR, "daily_token_limit", "codearts", 100)
            midnight = P._local_midnight()
            row = {"at": midnight + 60, "account": "ca-apply", "realm": "codearts",
                   "model": "m", "total_tokens": 100, "outcome": "completed"}
            with io.open(P.USAGE_LOG, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            _reset_daily_cache()
            P.apply_outlet_guards(refresh=True)
            self.assertEqual(acct.daily_token_limit, 100)
            self.assertEqual(acct.daily_tokens_today, 100)
            self.assertTrue(acct.daily_limit_blocked())
            # 清零（关闭）也立即推下去，不等重启。
            wb_settings.set_limit(P.ACCOUNTS_DIR, "daily_token_limit", "codearts", 0)
            P.apply_outlet_guards(refresh=True)
            self.assertEqual(acct.daily_token_limit, 0)
            self.assertFalse(acct.daily_limit_blocked())
        finally:
            pool.accounts = old_accounts
            wb_settings.set_limit(P.ACCOUNTS_DIR, "daily_token_limit", "codearts", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
