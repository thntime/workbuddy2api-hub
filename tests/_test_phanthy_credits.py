# -*- coding: utf-8 -*-
"""Phanthy 积分与每日签到：钱包口径、server_date、幂等键与 409。"""
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-phanthy-credits-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]

import wb_phanthy as P  # noqa: E402
from _fake_phanthy import start_server, stop_server, patch_phanthy_module  # noqa: E402

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] " + label)
    else:
        FAIL += 1
        print("  [FAIL] " + label + ("  " + str(extra)[:500] if extra else ""))


def _fresh(cfg):
    folder = os.path.join(ACCOUNTS, "phanthy")
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    P.invalidate_pool(ACCOUNTS)
    st = P.oauth_start(ACCOUNTS)
    P.oauth_complete(cfg, {"login_id": st["login_id"],
                           "callback": "https://code.phanthy.com/oauth/code/success?code=good-code&state="
                                       + st["state"]})
    return P.pool_for(ACCOUNTS, trigger_auto=False).accounts[0]


srv = start_server()
restore = patch_phanthy_module(P, "http://127.0.0.1:%d" % srv.server_port)
try:
    P.save_config(ACCOUNTS, {"enabled": True})
    cfg = P.load_config(ACCOUNTS)
    acct = _fresh(cfg)

    print("== wallet ==")
    result = P.refresh_credits(cfg)
    check("wallet.availablePoints stored as credits (no RMB conversion)",
          result.get("ok") and result["results"][0]["credits"] == 42.5
          and acct.available_credits() == 42.5, result)
    detail = P.credit_detail(cfg, acct.uid)
    check("credit detail returns wallet detail", detail.get("credits") == 42.5
          and "availablePoints" in detail.get("detail", {}), detail)
    st = P.overview(cfg)
    check("overview balance equals wallet value", st["accounts"][0]["credits"] == 42.5, st)

    print("== daily check-in ==")
    state = srv.state
    state["claimed"] = False
    state["server_date"] = "2026-12-23"
    state["claimed_at"] = 0
    acct.next_checkin_at = 0
    out = P.checkin(cfg, uids=[acct.uid])
    row = out["results"][0]
    check("first checkin is claimed on server_date",
          out["ok"] and row["status"] == "claimed" and row["day"] == "2026-12-23",
          out)
    check("claimed checkin schedules a future UTC+8 day boundary",
          acct.next_checkin_at > time.time() and row.get("checked_at", 0) > 0,
          (acct.next_checkin_at, row))
    claims = [r for r in state["requests"]
              if r["path"] == "/api/oauth/activities/daily-login/claim"]
    check("claim carries idempotency-key daily:<installationId>:<day>",
          claims and claims[-1]["headers"].get("Idempotency-Key")
          == "daily:%s:%s" % (acct.auth["installation_id"], "2026-12-23"),
          claims[-1]["headers"] if claims else None)
    check("claim body is exactly {}", claims and claims[-1]["body"] == b"{}")
    out2 = P.checkin(cfg, uids=[acct.uid])
    row2 = out2["results"][0]
    check("second checkin returns done and does not POST again",
          row2["status"] == "done" and state.get("claimed_at") == 1
          and len([r for r in state["requests"]
                   if r["path"] == "/api/oauth/activities/daily-login/claim"]) == 1,
          (out2, state.get("claimed_at")))

    print("== server_date / auto claim ==")
    state["claimed"] = False
    state["server_date"] = "2026-12-24"
    state["claimed_at"] = 0
    out3 = P.checkin(cfg, uids=[acct.uid])
    check("new server_date claims once with new day key",
          out3["results"][0]["status"] == "claimed"
          and out3["results"][0]["day"] == "2026-12-24"
          and state.get("claimed_at") == 1, out3)
    state["claimed"] = False
    state["server_date"] = ""
    cfg_no_claim = P.load_config(ACCOUNTS)
    cfg_no_claim["credits_auto_claim"] = False
    acct.auth["checked_in"] = ""
    out4 = P.checkin(cfg_no_claim, uids=[acct.uid])
    check("auto claim disabled leaves pending without POST",
          out4["results"][0]["status"] == "pending" and state.get("claimed_at") == 1,
          out4)
    check("missing server_date falls back to a UTC+8 date key",
          len(out4["results"][0]["day"]) == 10 and out4["results"][0]["day"][4] == "-",
          out4)

    print("== 409 ==")
    state["claimed"] = False
    state["server_date"] = "2026-12-25"
    state["claimed_at"] = 0
    state["force_claim_409"] = True
    out5 = P.checkin(cfg, uids=[acct.uid])
    state.pop("force_claim_409", None)
    check("409 is classified as already checked-in, not a hard failure",
          out5["ok"] and out5["results"][0]["status"] == "done", out5)

    print("== due scheduler ==")
    state["claimed"] = False
    state["server_date"] = "2026-12-26"
    acct.next_checkin_at = 0
    due = P.run_due_checkins(ACCOUNTS)
    check("run_due_checkins returns claimed result for due account",
          due and due[0]["status"] == "claimed", due)
    check("checkin result never contains tokens",
          "access_token" not in json.dumps(out) and "refresh_token" not in json.dumps(out))

    print("== credit sync ==")
    import wb_credit_sync
    check("credit sync registers phanthy interval",
          wb_credit_sync.MIN_INTERVAL_BY_REALM.get("phanthy") == 60.0)
    sync = wb_credit_sync.CreditAutoSync(object())
    key = ("phanthy", acct.uid)
    sync._pending[key] = {"first": 0, "last": 0,
                          "items": [((1, "k"), 10.0), ((2, "k"), 30.0)]}
    sync._baseline[key] = 42.5
    got = []
    sync._backfill_ledger = lambda allocs: (got.extend(allocs), len(allocs))[1]
    sync._process_key(key, time.monotonic(), refreshed=(True, 42.3))
    check("phanthy balance delta backfills by token weight",
          len(got) == 2 and abs(sum(a[1] for a in got) - 0.2) < 1e-9, got)
finally:
    stop_server(srv)
    restore()

print("\nRESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
