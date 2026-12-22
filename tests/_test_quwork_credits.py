# -*- coding: utf-8 -*-
"""QuWork 第五出口：积分（balance/refresh）与每日签到（status/claim/排程）测试。"""
import json
import os
import shutil
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-quwork-credits-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]

import wb_quwork as Q  # noqa: E402
from _fake_quwork import patch_quwork_module, start_server, stop_server  # noqa: E402

srv, state, base = start_server()
restore = patch_quwork_module(Q, base)


def _clear_accounts():
    path = os.path.join(ACCOUNTS, "quwork")
    if os.path.isdir(path):
        shutil.rmtree(path)
    Q.invalidate_pool()


def _import(uid=123, token="access-a", llm="sk-fake-quwork"):
    state["uid"] = uid
    return Q.import_credentials(Q.load_config(ACCOUNTS), {
        "accessToken": token, "llmToken": llm,
        "expiresAt": 4102444800000,
        "user": {"id": uid, "username": "tester"},
    })


def tearDownModule():
    restore()
    stop_server(srv)


class QuWorkCreditsTests(unittest.TestCase):
    def setUp(self):
        _clear_accounts()
        Q.save_config(ACCOUNTS, {"enabled": True, "credits_auto_claim": True})
        state.update({"uid": 123, "credit": "100.5", "can_claim": True,
                      "claimed": False, "consecutive_days": 2,
                      "next_refresh_at": int(time.time()) + 3600,
                      "status_calls": 0, "claim_calls": 0, "refresh_calls": 0,
                      "claim_fails": False, "fail_self": False,
                      "chat_mode": "text"})

    def test_credit_balance_update(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        state["credit"] = "88.25"
        res = Q.refresh_credits(cfg)
        self.assertEqual(res["refreshed"], ["123"])
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        self.assertEqual(acct.available_credits(), 88.25)
        detail = Q.credit_detail(cfg, "123")
        self.assertEqual(detail["credits"], 88.25)
        self.assertEqual(detail["detail"]["limited"], 10.0)
        self.assertEqual(detail["detail"]["permanent"], 90.5)

    def test_checkin_claim_and_schedule(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        res = Q.checkin(cfg, "123")
        self.assertTrue(res["ok"])
        self.assertEqual(res["checked"], 1)
        row = res["results"][0]
        self.assertEqual(row["status"], "claimed")
        self.assertEqual(row["points"], 100)
        self.assertGreaterEqual(state["claim_calls"], 1)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        self.assertTrue(acct.checked_in_today())
        self.assertGreater(acct.next_checkin_at, time.time() + 3600)
        self.assertLess(acct.next_checkin_at, time.time() + 3800)

        # 第二次：status 已经被假上游改成 claimed → already_claimed
        again = Q.checkin(cfg, "123")
        self.assertEqual(again["results"][0]["status"], "already_claimed")
        self.assertTrue(again["results"][0]["ok"])

    def test_due_checkin_respects_next_refresh(self):
        _import()
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        acct.next_checkin_at = time.time() + 3600
        self.assertEqual(Q.run_due_checkins(ACCOUNTS), 0)
        acct.next_checkin_at = time.time() - 1
        self.assertEqual(Q.run_due_checkins(ACCOUNTS), 1)

    def test_access_token_refresh(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        acct.auth["expires_at"] = int((time.time() + 10) * 1000)
        before = state["refresh_calls"]
        Q.ensure_access_token(acct, cfg)
        self.assertGreater(state["refresh_calls"], before)
        self.assertEqual(acct.access_token(), "access-refreshed")

    def test_credit_sync_touches_quwork(self):
        import wb_credit_sync
        self.assertEqual(wb_credit_sync.MIN_INTERVAL_BY_REALM.get("quwork"), 60.0)
        self.assertIn("quwork", wb_credit_sync.MIN_INTERVAL_BY_REALM)
        sync = wb_credit_sync.CreditAutoSync(object())
        sync._pending[("quwork", "123")] = {
            "first": 0, "last": 0, "items": [((1, "k"), 10.0), ((2, "k"), 30.0)]}
        sync._baseline[("quwork", "123")] = 100.5
        got = []
        sync._backfill_ledger = lambda allocs: (got.extend(allocs), len(allocs))[1]
        sync._process_key(("quwork", "123"), time.monotonic(), refreshed=(True, 100.3))
        self.assertEqual(len(got), 2)
        self.assertAlmostEqual(sum(a[1] for a in got), 0.2, places=6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
