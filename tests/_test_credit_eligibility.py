# -*- coding: utf-8 -*-
"""三出口额度耗尽后的资格判定与持久化快照（回归）。"""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

import wb_codearts as C  # noqa: E402
import wb_account_probe as P  # noqa: E402
import wb_checkin_schedule as S  # noqa: E402
import wb_quwork as Q  # noqa: E402
import wb_raccoon as R  # noqa: E402


class CreditEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-credit-eligible-")
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _qw_pool(self):
        pool = Q.QuWorkPool(self.dir, Q.load_config(self.dir))
        now = time.time()
        zero = pool.add({"uid": "q-zero", "access_token": "tok", "llm_token": "sk-1",
                         "credit": 0.0, "credit_at": now})
        return pool, zero

    def test_quwork_zero_credit_not_healthy_or_picked_and_snapshot_persisted(self):
        pool, zero = self._qw_pool()
        self.assertFalse(zero.healthy(), "已知零积分账号不应算健康")
        self.assertEqual(pool.stats()["healthy"], 0)
        self.assertEqual(Q.overview(Q.load_config(self.dir), force=True)["stats"]["healthy"], 0)
        self.assertIsNone(pool.pick(model="deepseek-flash"))

        pool.add({"uid": "q-good", "access_token": "tok2", "llm_token": "sk-2",
                  "credit": 12.0, "credit_at": time.time()})
        pool.bind_session("s-zero", "q-zero")
        picked = pool.pick(model="deepseek-flash", session_key="s-zero")
        self.assertEqual(picked.uid, "q-good", "粘性不能绕过耗尽")
        rotation = type("Allowed", (set,), {"rotation_order": ["q-zero", "q-good"]})(
            ["q-zero", "q-good"])
        picked = pool.pick(model="deepseek-flash", allowed_accounts=rotation)
        self.assertEqual(picked.uid, "q-good", "轮换不能绕过耗尽")

        pool.save_state()
        with open(os.path.join(self.dir, "quwork", "state.json"), encoding="utf-8") as fh:
            row = json.load(fh)["accounts"]["q-zero"]
        self.assertEqual(row["credits_remain"], 0.0)
        self.assertGreater(row["credits_at"], time.time() - 60)

    def test_quwork_stale_unknown_and_recharged_balance(self):
        pool, zero = self._qw_pool()
        zero.auth["credit_at"] = time.time() - 7 * 3600
        self.assertTrue(zero.healthy(), "超过6小时的旧快照不拦")
        zero.auth["credit"] = None
        self.assertTrue(zero.healthy(), "未知余额不拦")
        zero.auth["credit"] = 1.0
        zero.auth["credit_at"] = time.time()
        self.assertTrue(zero.healthy(), "回正自动恢复")
        self.assertEqual(pool.pick(model="deepseek-flash").uid, "q-zero")

    def _raccoon_pool(self):
        pool = R.RaccoonPool(self.dir, R.load_config(self.dir))
        now = time.time()
        zero = pool.add({"uid": "r-zero", "access_token": "tok",
                         "credit": 0.0, "credit_at": R._beijing_iso(now)})
        return pool, zero

    def test_raccoon_zero_credit_not_healthy_or_picked_and_snapshot_persisted(self):
        pool, zero = self._raccoon_pool()
        self.assertFalse(zero.healthy())
        self.assertEqual(pool.stats()["healthy"], 0)
        self.assertEqual(R.overview(R.load_config(self.dir), force=True)["stats"]["healthy"], 0)
        self.assertIsNone(pool.pick(model="sn-x"))

        pool.add({"uid": "r-good", "access_token": "tok2",
                  "credit": 12.0, "credit_at": R._beijing_iso()})
        pool.bind_session("s-zero", "r-zero")
        self.assertEqual(pool.pick(model="sn-x", session_key="s-zero").uid, "r-good")
        rotation = type("Allowed", (set,), {"rotation_order": ["r-zero", "r-good"]})(
            ["r-zero", "r-good"])
        self.assertEqual(pool.pick(model="sn-x", allowed_accounts=rotation).uid, "r-good")

        pool.save_state()
        with open(os.path.join(self.dir, "raccoon", "state.json"), encoding="utf-8") as fh:
            rows = {row["name"]: row for row in json.load(fh)}
        self.assertEqual(rows["r-zero"]["credits_remain"], 0.0)
        self.assertGreater(rows["r-zero"]["credits_at"], time.time() - 60)

    def test_raccoon_stale_unknown_and_recharged_balance(self):
        pool, zero = self._raccoon_pool()
        zero.auth["credit_at"] = R._beijing_iso(time.time() - 7 * 3600)
        self.assertTrue(zero.healthy())
        zero.auth["credit"] = None
        self.assertTrue(zero.healthy())
        zero.auth["credit"] = 1.0
        zero.auth["credit_at"] = R._beijing_iso()
        self.assertTrue(zero.healthy())
        self.assertEqual(pool.pick(model="sn-x").uid, "r-zero")

    def _codearts_pool(self):
        pool = C.CodeArtsPool(self.dir, C.load_config(self.dir))
        acct = pool.add({"user_id": "c-zero", "cloud_dragon_token": "tok"})
        now = time.time()
        acct._credit_remain = 0.0
        acct._credit_at = now
        return pool, acct

    def test_codearts_zero_credit_not_healthy_or_picked_and_snapshot_persisted(self):
        pool, zero = self._codearts_pool()
        self.assertFalse(zero.healthy())
        self.assertEqual(pool.stats()["healthy"], 0)
        self.assertEqual(C.health(C.load_config(self.dir), force=True)["healthy"], 0)
        self.assertIsNone(pool.pick(model="m"))

        pool.add({"user_id": "c-good", "cloud_dragon_token": "tok2"})
        good = pool.get("c-good")
        good._credit_remain = 12.0
        good._credit_at = time.time()
        pool.bind_session("s-zero", "c-zero")
        self.assertEqual(pool.pick(model="m", session_key="s-zero").uid, "c-good")
        rotation = type("Allowed", (set,), {"rotation_order": ["c-zero", "c-good"]})(
            ["c-zero", "c-good"])
        self.assertEqual(pool.pick(model="m", allowed_accounts=rotation).uid, "c-good")

        pool.save_state()
        with open(os.path.join(self.dir, "codearts", "state.json"), encoding="utf-8") as fh:
            rows = {row["name"]: row for row in json.load(fh)}
        self.assertEqual(rows["c-zero"]["credits_remain"], 0.0)
        self.assertGreater(rows["c-zero"]["credits_at"], time.time() - 60)

    def test_codearts_stale_unknown_and_recharged_balance(self):
        pool, zero = self._codearts_pool()
        zero._credit_at = time.time() - 7 * 3600
        self.assertTrue(zero.healthy())
        zero._credit_remain = None
        self.assertTrue(zero.healthy())
        zero._credit_remain = 1.0
        zero._credit_at = time.time()
        self.assertTrue(zero.healthy())
        self.assertEqual(pool.pick(model="m").uid, "c-zero")

    def test_upstream_exhaustion_marks_zero_snapshot_for_all_realms(self):
        q, qa = self._qw_pool()
        qa.auth["credit"], qa.auth["credit_at"] = 50.0, time.time()
        qa.mark_credit_exhausted()
        self.assertFalse(qa.healthy())
        self.assertIsNone(q.pick(model="deepseek-flash"))
        r, ra = self._raccoon_pool()
        ra.auth["credit"], ra.auth["credit_at"] = 50.0, R._beijing_iso()
        ra.mark_credit_exhausted()
        self.assertFalse(ra.healthy())
        c, ca = self._codearts_pool()
        ca._credit_remain, ca._credit_at = 50.0, time.time()
        ca.mark_credit_exhausted()
        self.assertFalse(ca.healthy())


class _ProbeStream:
    closed = False

    def __iter__(self):
        yield b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    def close(self):
        self.closed = True


class AccountProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-account-probe-")
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_choose_model_prefers_deepseek_and_handles_dicts(self):
        models = [{"id": "glm-5.2"}, {"id": "sn-deepseek-v4-flash"}]
        self.assertEqual(P.choose_model(models), "sn-deepseek-v4-flash")
        self.assertEqual(P.choose_model(["glm-5.2", "qwen3.8-flash"]), "glm-5.2")
        self.assertEqual(P.choose_model(["glm-5.2"], "missing"), "")

    def test_quwork_test_account_does_real_model_request(self):
        pool = Q.pool_for(self.dir, trigger_auto=False)
        acct = pool.add({"uid": "q-probe", "access_token": "tok",
                         "llm_token": "sk-1", "credit": 10, "credit_at": time.time()})
        seen = {}

        def fake_open_chat(config, body, allowed_accounts=None, **kwargs):
            seen["body"] = body
            seen["allowed"] = allowed_accounts
            return _ProbeStream(), acct, body["model"]

        with mock.patch("wb_quwork.accounts.fetch_balance",
                        return_value={"ok": True, "credits": 10}), \
             mock.patch("wb_quwork.chat.open_chat", side_effect=fake_open_chat):
            result = Q.test_account(Q.load_config(self.dir), "q-probe")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], "deepseek-flash")
        self.assertEqual(seen["allowed"], {"q-probe"})
        self.assertEqual(seen["body"]["messages"][0]["content"], "只回复OK")

    def test_raccoon_test_account_does_real_model_request(self):
        pool = R.pool_for(self.dir, trigger_auto=False)
        acct = pool.add({"uid": "r-probe", "access_token": "tok"})
        seen = {}

        def fake_open_chat(config, body, allowed_accounts=None, **kwargs):
            seen["body"] = body
            return _ProbeStream(), acct, body["model"]

        models = [{"id": "sn-deepseek-v4-flash"}, {"id": "sn-glm-5-3"}]
        with mock.patch.object(R, "_ensure_token"), \
             mock.patch.object(R, "get_user_info", return_value=("r-probe", "", "", {})), \
             mock.patch.object(R, "ensure_models", return_value=models), \
             mock.patch.object(R, "fetch_balance", return_value={"remain": 10}), \
             mock.patch.object(R, "open_chat", side_effect=fake_open_chat):
            result = R.test_account(R.load_config(self.dir), "r-probe")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], "sn-deepseek-v4-flash")
        self.assertIn("messages", seen["body"])


class CheckinScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-checkin-schedule-")
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_daily_slots_are_stable_distinct_and_inside_window(self):
        window = S.get_window("", "quwork")
        self.assertEqual(window, ((8, 0), (22, 0)))
        slots = [S.slot_for_date("u%d" % i, __import__("datetime").date(2026, 12, 25), window)
                 for i in range(8)]
        self.assertEqual(len(set(slots)), 8)
        self.assertTrue(all(slots[i] == S.slot_for_date(
            "u%d" % i, __import__("datetime").date(2026, 12, 25), window) for i in range(8)))
        self.assertTrue(all(not S.is_midnight(ts) for ts in slots))

    def test_window_and_threshold_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(S.set_window(d, "raccoon", "09:30", "21:15"), ((9, 30), (21, 15)))
            self.assertEqual(S.get_window(d, "raccoon"), ((9, 30), (21, 15)))
            self.assertEqual(S.set_low_credit_threshold(d, "quwork", 12.5), 12.5)
            self.assertEqual(S.low_credit_threshold(d, "quwork"), 12.5)

    def test_codearts_cross_process_refresh_single_writer(self):
        pool = C.pool_for(self.dir, trigger_auto=False)
        acct = pool.add({"user_id": "c-refresh", "cloud_dragon_token": "old",
                         "refresh_token": "rt-old",
                         "expiration": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                     time.gmtime(time.time() + 3600))})
        acct.auth = C.save_auth(self.dir, acct.auth)
        pool2 = C.CodeArtsPool(self.dir, C.load_config(self.dir))
        acct2 = pool2.get("c-refresh")
        calls = []

        def fake_refresh(auth, **kwargs):
            calls.append(auth.get("refresh_token"))
            time.sleep(0.3)
            return {"user_id": "c-refresh", "refresh_token": "rt-new",
                    "credentials": {"security_token": "new", "access_key_id": "ak",
                                    "secret_access_key": "sk",
                                    "expiration": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                time.gmtime(time.time() + 7200))}}

        errors = []

        def run(a):
            try:
                C._ensure_token(a, force=True, failed_token="old")
            except Exception as exc:
                errors.append(exc)

        with mock.patch.object(C, "refresh_token_for", side_effect=fake_refresh):
            ts = [threading.Thread(target=run, args=(a,)) for a in (acct, acct2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(errors, [])
        self.assertEqual(calls, ["rt-old"])
        self.assertEqual(acct.auth.get("cloud_dragon_token"), "new")
        self.assertEqual(acct2.auth.get("cloud_dragon_token"), "new")

    def test_quwork_refresh_skew_and_hourly_limit_roundtrip(self):
        cfg = Q.save_config(self.dir, {"enabled": True, "hourly_limit": 1,
                                       "refresh_skew_seconds": 120})
        self.assertEqual(cfg["hourly_limit"], 1)
        self.assertEqual(cfg["refresh_skew_seconds"], 120.0)
        pool = Q.QuWorkPool(self.dir, cfg)
        acct = pool.add({"uid": "q-limit", "access_token": "tok", "llm_token": "sk-1",
                         "credit": 10.0, "credit_at": time.time()})
        self.assertEqual(pool.pick(model="deepseek-flash").uid, "q-limit")
        self.assertTrue(pool.acquire(acct))
        pool.release(acct)
        self.assertIsNone(pool.pick(model="deepseek-flash"))

    def test_codearts_test_account_does_real_model_request(self):
        pool = C.pool_for(self.dir, trigger_auto=False)
        acct = pool.add({"user_id": "c-probe", "cloud_dragon_token": "tok"})
        seen = {}

        def fake_open_chat(config, body, allowed_accounts=None, **kwargs):
            seen["body"] = body
            return _ProbeStream(), acct, body["model"]

        def fake_models(acct, **kwargs):
            acct.models = [{"id": "deepseek-v4.1-flash-1017"}]
            return acct.models

        info = {"credits": {"total": {"remain": 10.0}}}
        with mock.patch.object(C, "_ensure_token"), \
             mock.patch.object(C, "ensure_models", side_effect=fake_models), \
             mock.patch.object(C, "fetch_account_info", return_value=info), \
             mock.patch.object(C, "open_chat", side_effect=fake_open_chat):
            result = C.test_account(C.load_config(self.dir), "c-probe")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], "deepseek-v4.1-flash-1017")
        self.assertIn("messages", seen["body"])


class BrowserProfileTests(unittest.TestCase):
    def test_raccoon_browser_profile_is_per_account_stable_and_persisted(self):
        from wb_raccoon_claim_live import ensure_browser_profile
        with tempfile.TemporaryDirectory(prefix="wb-browser-profile-") as d:
            pool = R.pool_for(d, trigger_auto=False)
            a = pool.add({"uid": "r-one", "access_token": "tok"})
            b = pool.add({"uid": "r-two", "access_token": "tok"})
            pa = ensure_browser_profile(a)
            pb = ensure_browser_profile(b)
            self.assertNotEqual(pa["name"], pb["name"])
            self.assertNotEqual(pa["viewport"], pb["viewport"])
            self.assertEqual(pa, ensure_browser_profile(a))
            R.invalidate_pool(d)
            pool2 = R.pool_for(d, trigger_auto=False)
            self.assertEqual(pool2.get("r-one").auth["browser_profile"], pa)
class LowCreditRescueTests(unittest.TestCase):
    def test_raccoon_low_credit_rescue_runs_once_and_skips_signed(self):
        class A:
            uid = "r-low"
            disabled = False
            tasks_enabled = True
            checked = False
            def checked_in_today(self, now=None):
                return self.checked
            def available_credits(self):
                return 0.0
        a = A()
        pool = type("P", (), {"accounts": [a]})()
        with mock.patch.object(R, "checkin_account", return_value={"ok": False, "status": "not_claimable"}) as chk, \
             mock.patch.object(R, "fetch_balance", return_value={"remain": 0.0}) as bal:
            R.rescue_low_credit({"accounts_dir": "low-credit-test", "daily_claim_browser": False}, pool)
            R.rescue_low_credit({"accounts_dir": "low-credit-test", "daily_claim_browser": False}, pool)
        self.assertEqual(chk.call_count, 1)
        self.assertEqual(bal.call_count, 1)
        a.checked = True
        with mock.patch.object(R, "checkin_account") as chk2:
            R.rescue_low_credit({"accounts_dir": "low-credit-test", "daily_claim_browser": False}, pool)
        self.assertEqual(chk2.call_count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
