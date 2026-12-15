# -*- coding: utf-8 -*-
"""API Key 轮播模式：字段、选号、账号同步与面板保存。

Run with: python tests/_test_key_account_rotation.py
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

import wb_accounts
import wb_proxy as P
import wb_settings as S


def _account(uid, realm="intl", **extra):
    data = {"uid": uid, "accessToken": "token-" + uid, "realm": realm}
    data.update(extra)
    return wb_accounts.Account(data)


class FakeRequest(object):
    """只借 /settings/save 的 Handler 实现。"""

    _handle_settings_save = P.Handler._handle_settings_save

    def __init__(self, payload):
        self.payload = payload
        self.answering = []

    def _payload_or_error(self, allow_list=False):
        return self.payload

    def _error(self, status, message, kind=""):
        self.answering.append(("error", status, message))
        return status, message

    def _json(self, status, payload):
        self.answering.append(("json", status, payload))
        return status, payload


class KeyRotationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self._old_dir = P.ACCOUNTS_DIR
        self._old_pool = P.POOL
        P.ACCOUNTS_DIR = self.dir
        P.POOL = None

    def tearDown(self):
        P.POOL = self._old_pool
        P.ACCOUNTS_DIR = self._old_dir
        self.tmp.cleanup()

    def _save_settings(self, payload):
        request = FakeRequest(payload)
        with mock.patch.object(P, "ACCOUNTS_DIR", self.dir):
            request._handle_settings_save()
        for kind, status, _ in request.answering:
            if kind == "error":
                self.fail("save rejected with %s" % status)
        return P.runtime_settings_view()

    def _raw_keys(self):
        path = S.settings_path(self.dir)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("api_keys") or []

    def _pool(self, accounts):
        pool = wb_accounts.AccountPool(self.dir)
        for account in accounts:
            pool.add(account)
        return pool

    def test_rotation_fields_and_ordered_scope_survive_a_reload(self):
        S.set_api_keys(self.dir, [{
            "id": "rot-1", "name": "按顺序", "key": "key-rot-1111",
            "realm": "intl", "account_mode": "rotation",
            "rotation_accounts": ["uid-b", "uid-a", "uid-c"],
            "accounts": ["uid-legacy"],
        }])
        entry = S.api_keys(self.dir)[0]
        self.assertEqual(entry["account_mode"], "rotation")
        self.assertEqual(entry["rotation_accounts"], ["uid-b", "uid-a", "uid-c"])
        scope = S.key_allowed_accounts(entry)
        self.assertIsNotNone(scope)
        self.assertEqual(scope, {"uid-a", "uid-b", "uid-c"})
        self.assertEqual(getattr(scope, "rotation_order", None),
                         ["uid-b", "uid-a", "uid-c"])
        self.assertTrue(S.key_allows_account(entry, "uid-b"))
        self.assertFalse(S.key_allows_account(entry, "uid-legacy"))

        raw = self._raw_keys()[0]
        self.assertEqual(raw["rotation_accounts"], ["uid-b", "uid-a", "uid-c"])

    def test_allowlist_empty_is_unrestricted_but_rotation_empty_fails_closed(self):
        self.assertIsNone(S.key_allowed_accounts(
            {"accounts": [], "account_mode": "allow"}))
        self.assertTrue(S.key_allows_account(
            {"accounts": [], "account_mode": "allow"}, "any"))

        empty = S.key_allowed_accounts(
            {"accounts": ["uid-legacy"], "account_mode": "rotation",
             "rotation_accounts": []})
        self.assertIsNotNone(empty, "轮播空列表不能退化成不限")
        self.assertEqual(set(empty), set())
        self.assertFalse(S.key_allows_account(
            {"account_mode": "rotation", "rotation_accounts": []}, "uid-a"))

    def test_rotation_pick_uses_order_and_ignores_affinity_and_weight(self):
        accounts = [_account("uid-a"), _account("uid-b"), _account("uid-c")]
        pool = self._pool(accounts)
        # 正序 A 权重更高、会话还粘着 A 和 C，轮播仍必须从 B 开始。
        pool.get("uid-b").weight = 1
        pool.get("uid-a").weight = 9
        pool.affinity.bind("sid", "uid-a")
        pool.affinity.bind("sid", "uid-c")
        S.set_api_keys(self.dir, [{
            "id": "rot-2", "name": "顺序", "key": "key-rot-2222",
            "realm": "intl", "account_mode": "rotation",
            "rotation_accounts": ["uid-b", "uid-a", "uid-c"],
        }])
        scope = S.key_allowed_accounts(S.api_keys(self.dir)[0])
        picked = pool.pick_for_session(realm="intl", session_key="sid",
                                       model="deepseek-v4.1-flash",
                                       allowed=scope)
        self.assertIsNotNone(picked)
        self.assertEqual(picked.uid, "uid-b")

    def test_rotation_skips_banned_disabled_and_model_cooling_accounts(self):
        now = time.time()
        accounts = [
            _account("uid-banned", accountBanned=True, bannedAt=now),
            _account("uid-disabled", enabled=False),
            _account("uid-cooling"),
            _account("uid-ready"),
        ]
        accounts[2].model_cooldowns["deepseek-v4.1-flash"] = now + 3600
        pool = self._pool(accounts)
        S.set_api_keys(self.dir, [{
            "id": "rot-3", "name": "跳过不可用", "key": "key-rot-3333",
            "realm": "intl", "account_mode": "rotation",
            "rotation_accounts": ["uid-banned", "uid-disabled",
                                  "uid-cooling", "uid-ready"],
        }])
        scope = S.key_allowed_accounts(S.api_keys(self.dir)[0])
        picked = pool.pick_for_session(realm="intl", model="deepseek-v4.1-flash",
                                       allowed=scope)
        self.assertEqual(picked and picked.uid, "uid-ready")

    def test_new_and_deleted_accounts_sync_rotation_lists(self):
        S.set_api_keys(self.dir, [
            {"id": "rot-sync", "name": "轮播", "key": "key-rot-4444",
             "realm": "intl", "account_mode": "rotation",
             "rotation_accounts": []},
            {"id": "allow-sync", "name": "白名单", "key": "key-allow-4444",
             "realm": "intl", "account_mode": "allow",
             "accounts": ["uid-seed"]},
            {"id": "rot-empty-realm", "name": "跟随出口", "key": "key-rot-5555",
             "realm": "", "account_mode": "rotation",
             "rotation_accounts": []},
        ])
        pool = self._pool([_account("uid-a"), _account("uid-b")])
        rows = {k["id"]: k for k in S.api_keys(self.dir)}
        self.assertEqual(rows["rot-sync"]["rotation_accounts"], ["uid-a", "uid-b"])
        self.assertEqual(rows["allow-sync"]["accounts"], ["uid-seed"])
        self.assertEqual(rows["rot-empty-realm"]["rotation_accounts"], [])

        pool.remove("uid-a")
        rows = {k["id"]: k for k in S.api_keys(self.dir)}
        self.assertEqual(rows["rot-sync"]["rotation_accounts"], ["uid-b"])

        pool.add(_account("uid-c", realm="cn"))
        rows = {k["id"]: k for k in S.api_keys(self.dir)}
        self.assertEqual(rows["rot-sync"]["rotation_accounts"], ["uid-b"])

    def test_switching_to_rotation_with_empty_list_initializes_same_realm(self):
        self.pool = self._pool(
            [_account("uid-a"), _account("uid-b"), _account("uid-c", realm="cn")])
        P.POOL = self.pool
        S.set_api_keys(self.dir, [{
            "id": "rot-init", "name": "切换", "key": "key-rot-6666",
            "realm": "intl", "account_mode": "allow", "accounts": [],
        }])
        self._save_settings({"api_keys": [{
            "id": "rot-init", "name": "切换", "key": "", "realm": "intl",
            "models": [], "enabled": True, "accounts": [],
            "account_mode": "rotation", "rotation_accounts": [],
        }], "deleted_api_key_ids": []})
        rows = {k["id"]: k for k in S.api_keys(self.dir)}
        self.assertEqual(rows["rot-init"]["rotation_accounts"],
                         ["uid-a", "uid-b"])

    def test_manual_order_and_removal_roundtrip_through_settings_save(self):
        S.set_api_keys(self.dir, [{
            "id": "rot-edit", "name": "手工", "key": "key-rot-7777",
            "realm": "intl", "account_mode": "rotation",
            "rotation_accounts": ["uid-a", "uid-b"],
        }])
        self._save_settings({"api_keys": [{
            "id": "rot-edit", "name": "手工", "key": "", "realm": "intl",
            "models": [], "enabled": True, "accounts": [],
            "account_mode": "rotation",
            "rotation_accounts": ["uid-b"],
        }], "deleted_api_key_ids": []})
        stored = S.api_keys(self.dir)[0]
        self.assertEqual(stored["account_mode"], "rotation")
        self.assertEqual(stored["rotation_accounts"], ["uid-b"])
        self.assertEqual(self._raw_keys()[0]["rotation_accounts"], ["uid-b"])

    def test_old_panel_omitting_new_fields_keeps_rotation_config(self):
        S.set_api_keys(self.dir, [{
            "id": "rot-keep", "name": "保留", "key": "key-rot-8888",
            "realm": "intl", "account_mode": "rotation",
            "rotation_accounts": ["uid-a", "uid-b"],
        }])
        # 旧面板只认识旧字段，提交里没有 account_mode / rotation_accounts。
        self._save_settings({"api_keys": [{
            "id": "rot-keep", "name": "保留", "key": "", "realm": "intl",
            "models": [], "enabled": True, "accounts": [],
        }], "deleted_api_key_ids": []})
        stored = S.api_keys(self.dir)[0]
        self.assertEqual(stored["account_mode"], "rotation")
        self.assertEqual(stored["rotation_accounts"], ["uid-a", "uid-b"])

    def test_runtime_settings_view_exposes_both_new_fields(self):
        S.set_api_keys(self.dir, [{
            "id": "rot-view", "name": "展示", "key": "key-rot-9999",
            "realm": "intl", "account_mode": "rotation",
            "rotation_accounts": ["uid-a", "uid-b"],
        }])
        row = P.runtime_settings_view()["api_keys"][0]
        self.assertEqual(row["account_mode"], "rotation")
        self.assertEqual(row["rotation_accounts"], ["uid-a", "uid-b"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
