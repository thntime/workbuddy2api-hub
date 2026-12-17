# -*- coding: utf-8 -*-
"""免费模型 6004 检测上限前 5M 的提前降级。

所有数据都在临时目录里：usage.jsonl 是假上游请求，modelCaps 是上一条
6004 留下的检测值；不访问任何真实上游。

Run with: python tests/_test_free_model_early_switch.py
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

_TMP = tempfile.mkdtemp(prefix="wb-early-switch-")
_ACCOUNTS_DIR = os.environ["ACCOUNTS_DIR"] = os.path.join(_TMP, "accounts")
os.environ["WB_PROXY_USAGE_DIR"] = _TMP
os.makedirs(_ACCOUNTS_DIR, exist_ok=True)

import wb_accounts
import wb_settings as S
import wb_usage_events
import wb_proxy as P

HOUR = 3600
MODEL = "deepseek-v4.1-flash"
PAID = "deepseek-v4.1-flash-sg"
OTHER = "hy4-preview-f"
OTHER_TARGET = "glm-5.3"


class _DummyResp(object):
    def read(self):
        return b'{"id":"ok"}'

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _StubPool(object):
    def __init__(self, accounts):
        self.accounts = list(accounts)
        self.affinity = wb_accounts.SessionAffinity()

    def get(self, uid):
        return None

    def count_ready(self, realm, model=None, allowed=None):
        return sum(1 for a in self.accounts
                   if a.realm == realm and (allowed is None or a.uid in allowed)
                   and a.ready(model=model))

    def pick_for_session(self, realm=None, session_key=None, exclude=(),
                         model=None, page=None, allowed=None):
        for a in self.accounts:
            if a.realm != realm or a.uid in exclude:
                continue
            if allowed is not None and a.uid not in allowed:
                continue
            if a.ready(model=model):
                return a
        return None

    def apply_remaining_weights(self, weights=None):
        return None


def _account(uid="early-1", realm="intl"):
    return wb_accounts.Account({
        "uid": uid, "accessToken": "token", "realm": realm,
    })


def _usage_row(at, uid, tokens, model=MODEL, realm="intl"):
    return {
        "at": at, "iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(at)),
        "model": model, "stream": True, "outcome": "completed",
        "total_tokens": tokens, "account": uid, "realm": realm,
    }


def _write_log(rows):
    with io.open(P.USAGE_LOG, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _write_event(event):
    with io.open(P.LIMIT_EVENTS_FILE, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _clear_file(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _restart_fold():
    with P._remaining_state_lock:
        P._remaining_state.clear()
        P._remaining_state.update({
            "events": [], "keys": set(), "usage": {}, "day": "",
            "log": {"offset": 0, "key": None, "tail": b""},
            "file": {"offset": 0, "key": None, "tail": b""},
        })
    with P._remaining_cache_lock:
        P._remaining_cache.update({"at": 0.0, "built_at": 0.0, "data": None})


class EarlySwitchTests(unittest.TestCase):
    def setUp(self):
        self._old_dir = P.ACCOUNTS_DIR
        self._old_pool = P.POOL
        self._old_urlopen = wb_accounts.urlopen
        self._old_live = P._intl_live_model_ids
        self.temp = tempfile.TemporaryDirectory(prefix="wb-early-accounts-")
        P.ACCOUNTS_DIR = self.temp.name
        P.POOL = None
        P._intl_live_model_ids = frozenset((MODEL, PAID, OTHER, OTHER_TARGET))
        P.CONTENT_RESCUE.reset()
        P.PROMPT_DEGRADE.reset()
        _clear_file(P.USAGE_LOG)
        _clear_file(P.LIMIT_EVENTS_FILE)
        _clear_file(P.ESTIMATE_DAILY_FILE)
        P._estimate_daily_cache["entry"] = (
            (P.ESTIMATE_DAILY_FILE, None, None), {})
        _restart_fold()

    def tearDown(self):
        P.CONTENT_RESCUE.reset()
        P.PROMPT_DEGRADE.reset()
        wb_accounts.urlopen = self._old_urlopen
        P.POOL = self._old_pool
        P.ACCOUNTS_DIR = self._old_dir
        P._intl_live_model_ids = self._old_live
        self.temp.cleanup()

    def _chain(self, chains):
        S.set_model_fallback_config(P.ACCOUNTS_DIR, {
            "enabled": True, "auto_chain": False, "chains": chains,
        })

    def _margin(self, value):
        S.set_free_cap_early_margin_m(P.ACCOUNTS_DIR, value)

    def _request(self, account, model=MODEL, margin=5):
        tried = []

        def fake_urlopen(req, timeout=None, proxy=None):
            tried.append(json.loads(req.data.decode("utf-8"))["model"])
            return _DummyResp()

        wb_accounts.urlopen = fake_urlopen
        P.POOL = _StubPool([account])
        resp, picked, _ = P.open_upstream(
            {"model": model, "messages": [{"role": "user", "content": "hi"}]},
            target_realm="intl",
        )
        self.assertIs(picked, account)
        return resp, tried

    def _cap(self, account, model=MODEL, tokens=50_000_000):
        now = time.time()
        account.model_caps[model] = {
            "at": now - 2 * HOUR, "reset": now - HOUR, "tokens": tokens,
        }

    def test_flash_44_9m_stays_free_and_45m_switches_to_sg(self):
        self._chain({MODEL: [PAID]})
        self._margin(5)
        now = time.time()

        free = _account("early-free")
        self._cap(free)
        _write_log([_usage_row(now - 1800, free.uid, 44_900_000)])
        resp, tried = self._request(free)
        resp.close()
        self.assertEqual(tried, [MODEL])
        self.assertFalse(getattr(resp, "_wb_billed_model", None))

        # 同一份数据多 0.1M：窗口到 45M，下一单提前走 -sg。
        _clear_file(P.USAGE_LOG)
        _restart_fold()
        paid = _account("early-paid")
        self._cap(paid)
        _write_log([_usage_row(now - 1800, paid.uid, 45_000_000)])
        resp, tried = self._request(paid)
        resp.close()
        self.assertEqual(tried, [PAID])
        self.assertEqual(getattr(resp, "_wb_billed_model", None), PAID)
        self.assertEqual(getattr(resp, "_wb_fallback_from", None), MODEL)

    def test_another_free_model_uses_its_own_detected_cap(self):
        self._chain({OTHER: [OTHER_TARGET]})
        self._margin(5)
        now = time.time()
        acc = _account("early-other")
        self._cap(acc, model=OTHER, tokens=20_000_000)
        _write_log([_usage_row(now - 1800, acc.uid, 15_000_000, model=OTHER)])
        resp, tried = self._request(acc, model=OTHER)
        resp.close()
        self.assertEqual(tried, [OTHER_TARGET])
        self.assertEqual(getattr(resp, "_wb_fallback_from", None), OTHER)

    def test_no_detection_no_chain_and_margin_zero_do_not_switch(self):
        now = time.time()
        self.assertEqual(S.free_cap_early_margin_m(P.ACCOUNTS_DIR), 0)

        self._chain({MODEL: [PAID]})
        self._margin(0)
        a = _account("early-margin0")
        self._cap(a)
        _write_log([_usage_row(now - 1800, a.uid, 45_000_000)])
        resp, tried = self._request(a, margin=0)
        resp.close()
        self.assertEqual(tried, [MODEL])

        self._chain({})
        self._margin(5)
        _clear_file(P.USAGE_LOG)
        _restart_fold()
        b = _account("early-nochain")
        self._cap(b)
        _write_log([_usage_row(now - 1800, b.uid, 45_000_000)])
        resp, tried = self._request(b)
        resp.close()
        self.assertEqual(tried, [MODEL])

        self._chain({MODEL: [PAID]})
        self._margin(5)
        _clear_file(P.USAGE_LOG)
        _restart_fold()
        c = _account("early-nocap")
        _write_log([_usage_row(now - 1800, c.uid, 45_000_000)])
        resp, tried = self._request(c)
        resp.close()
        self.assertEqual(tried, [MODEL])

    def test_a_detected_cap_at_or_below_five_megatokens_never_switches(self):
        self._chain({MODEL: [PAID]})
        self._margin(5)
        now = time.time()
        acc = _account("early-lowcap")
        self._cap(acc, tokens=5_000_000)
        _write_log([_usage_row(now - 1800, acc.uid, 4_000_000)])
        resp, tried = self._request(acc)
        resp.close()
        self.assertEqual(tried, [MODEL])

    def test_existing_6004_event_sample_is_used_when_account_cap_lacks_tokens(self):
        self._chain({MODEL: [PAID]})
        self._margin(5)
        now = time.time()
        acc = _account("early-legacy")
        acc.model_caps[MODEL] = {"at": now - 2 * HOUR, "reset": now - HOUR}
        _write_log([_usage_row(now - 1800, acc.uid, 45_000_000)])
        _write_event({
            "at": now - 2 * HOUR, "account": acc.uid, "model": MODEL,
            "realm": "intl", "reset": now - HOUR, "sample": 50_000_000,
        })
        _restart_fold()
        resp, tried = self._request(acc)
        resp.close()
        self.assertEqual(tried, [PAID])

    def test_6004_cap_tokens_are_stored_and_new_detection_updates_them(self):
        acc = _account("early-cap-update")
        reset = time.time() + 600
        self.assertTrue(acc.note_model_cap(MODEL, reset, tokens=50_000_000))
        self.assertEqual(acc.model_caps[MODEL]["tokens"], 50_000_000)
        # 同一个窗口重复调用不重写。
        self.assertFalse(acc.note_model_cap(MODEL, reset, tokens=50_000_000))
        # 下一窗口的新样本必须更新上限。
        reset2 = reset + 3600
        self.assertTrue(acc.note_model_cap(MODEL, reset2, tokens=60_000_000))
        self.assertEqual(acc.model_caps[MODEL]["tokens"], 60_000_000)

    def test_window_reset_restores_free_and_uses_estimated_when_no_recent_reset(self):
        now = time.time()
        acc = _account("early-window")
        reset = now - 2 * HOUR
        acc.model_caps[MODEL] = {
            "at": reset - HOUR, "reset": reset, "tokens": 50_000_000,
        }
        _write_log([_usage_row(reset + 600, acc.uid, 45_000_000)])
        _restart_fold()
        payload_now = P._remaining_payload(now=now, accounts=[acc])
        snap = P.early_switch_snapshot(acc, MODEL, 5, payload=payload_now)
        self.assertTrue(snap["switch"])
        self.assertFalse(snap["estimated"])

        # 24h 后旧的 45M 不再属于当前窗口（没有上游新 reset 时用滚动估算）。
        later = now + 24 * HOUR
        payload_later = P._remaining_payload(now=later, accounts=[acc])
        snap2 = P.early_switch_snapshot(acc, MODEL, 5, payload=payload_later)
        self.assertFalse(snap2["switch"])

        # 没有近期 reset 的组合本来就走估算窗口，并带 estimated 标记。
        acc2 = _account("early-estimated")
        acc2.model_caps[MODEL] = {
            "at": now - 31 * HOUR, "reset": now - 30 * HOUR,
            "tokens": 50_000_000,
        }
        _write_log([_usage_row(now - HOUR, acc2.uid, 45_000_000)])
        _restart_fold()
        payload_est = P._remaining_payload(now=now, accounts=[acc2])
        snap3 = P.early_switch_snapshot(acc2, MODEL, 5, payload=payload_est)
        # 样本只对其 reset 后的一个 24h 窗口有效；更早的样本不能永久早切。
        self.assertFalse(snap3["switch"])
        self.assertTrue(snap3["estimated"])

    def test_cap_sample_expires_after_one_window_and_relearns(self):
        now = time.time()

        def snap(account, used, margin=5):
            reset = float(account.model_caps[MODEL]["reset"])
            payload = {"rows": [{
                "uid": account.uid, "model": MODEL, "used": used,
                "estimated": False, "cooling": reset > time.time(),
            }]}
            return P.early_switch_snapshot(account, MODEL, margin,
                                           payload=payload)

        valid = _account("early-ttl-valid")
        valid.model_caps[MODEL] = {
            "at": now - 2 * HOUR, "reset": now - HOUR,
            "tokens": 50_000_000,
        }
        self.assertTrue(snap(valid, 45_000_000)["switch"])
        self.assertFalse(snap(valid, 44_900_000)["switch"])
        self.assertFalse(snap(valid, 45_000_000, margin=0)["switch"])

        boundary = _account("early-ttl-boundary")
        boundary.model_caps[MODEL] = {
            "at": now - 25 * HOUR, "reset": now - 24 * HOUR,
            "tokens": 50_000_000,
        }
        self.assertFalse(snap(boundary, 45_000_000)["switch"])
        just_inside = _account("early-ttl-just-inside")
        just_inside.model_caps[MODEL] = {
            "at": now - 25 * HOUR, "reset": now - 24 * HOUR + 60,
            "tokens": 50_000_000,
        }
        self.assertTrue(snap(just_inside, 45_000_000)["switch"])

        expired = _account("early-ttl-expired")
        expired.model_caps[MODEL] = {
            "at": now - 31 * HOUR, "reset": now - 30 * HOUR,
            "tokens": 50_000_000,
        }
        stale = snap(expired, 45_000_000)
        self.assertFalse(stale["switch"])
        self.assertEqual(stale["cap"], 50_000_000)
        # 过期样本不能因旧 used 很高继续生效，也不能凭空猜新上限。
        self.assertFalse(snap(expired, 49_999_999)["switch"])

        new_reset = now + HOUR
        self.assertTrue(expired.note_model_cap(
            MODEL, new_reset, tokens=60_000_000))
        self.assertFalse(snap(expired, 60_000_000)["switch"])
        expired.model_caps[MODEL]["reset"] = now - HOUR
        self.assertTrue(snap(expired, 55_000_000)["switch"])
        self.assertFalse(snap(expired, 54_900_000)["switch"])

        lowered = _account("early-ttl-lowered")
        lowered.model_caps[MODEL] = {
            "at": now - 2 * HOUR, "reset": now - HOUR,
            "tokens": 50_000_000,
        }
        self.assertFalse(snap(lowered, 40_000_000)["switch"])
        new_reset = now + 2 * HOUR
        self.assertTrue(lowered.note_model_cap(
            MODEL, new_reset, tokens=40_000_000))
        self.assertEqual(lowered.model_caps[MODEL]["tokens"], 40_000_000)
        self.assertEqual(lowered.model_caps[MODEL]["reset"], new_reset)
        lowered.model_caps[MODEL]["reset"] = now - HOUR
        self.assertTrue(snap(lowered, 35_000_000)["switch"])
        self.assertFalse(snap(lowered, 34_900_000)["switch"])

    def test_upstream_usage_records_requested_final_and_fallback(self):
        self._chain({MODEL: [PAID]})
        self._margin(5)
        now = time.time()
        acc = _account("early-record")
        self._cap(acc)
        _write_log([_usage_row(now - 1800, acc.uid, 45_000_000)])
        resp, tried = self._request(acc)
        self.assertEqual(tried, [PAID])
        captured = {}

        def fake_record(model, usage, **kwargs):
            captured["model"] = model
            captured["usage"] = usage
            captured.update(kwargs)

        with mock.patch.object(P, "record_usage", fake_record):
            wb_usage_events.record_upstream_usage(
                resp, MODEL, {"total_tokens": 1})
        resp.close()
        self.assertEqual(captured["model"], PAID)
        self.assertEqual(captured["requested_model"], MODEL)
        self.assertEqual(captured["fallback_from"], MODEL)

    def test_remaining_payload_marks_early_switch_rows(self):
        """剩余用量行在达到阈值时带 early_switch，供面板显示黄色「模型降级」。"""
        self._chain({MODEL: [PAID]})
        self._margin(5)
        now = time.time()
        acc = _account("early-mark")
        self._cap(acc)
        _write_log([_usage_row(now - 1800, acc.uid, 45_000_000)])
        _restart_fold()
        payload = P._remaining_payload(now=now, accounts=[acc])
        row = next(r for r in payload["rows"]
                   if r["uid"] == acc.uid and r["model"] == MODEL)
        self.assertEqual(row.get("early_switch"), {
            "target": PAID, "threshold": 45_000_000,
            "cap": 50_000_000, "margin_m": 5,
        })

        # 未到阈值：不出现标记。
        _write_log([_usage_row(now - 1800, acc.uid, 44_900_000)])
        _restart_fold()
        payload = P._remaining_payload(now=now, accounts=[acc])
        row = next(r for r in payload["rows"]
                   if r["uid"] == acc.uid and r["model"] == MODEL)
        self.assertNotIn("early_switch", row)

        # 余量关掉：不出现标记（与请求路径 margin=0 关闭一致）。
        self._margin(0)
        _write_log([_usage_row(now - 1800, acc.uid, 45_000_000)])
        _restart_fold()
        payload = P._remaining_payload(now=now, accounts=[acc])
        row = next(r for r in payload["rows"]
                   if r["uid"] == acc.uid and r["model"] == MODEL)
        self.assertNotIn("early_switch", row)

        # 冷却中（reset 在未来）：请求路径不会早切，面板也不标。
        self._margin(5)
        cooling = _account("early-mark-cooling")
        cooling.model_caps[MODEL] = {
            "at": now - 2 * HOUR, "reset": now + HOUR, "tokens": 50_000_000,
        }
        _write_log([_usage_row(now - 1800, cooling.uid, 45_000_000)])
        _restart_fold()
        payload = P._remaining_payload(now=now, accounts=[cooling])
        row = next(r for r in payload["rows"]
                   if r["uid"] == cooling.uid and r["model"] == MODEL)
        self.assertTrue(row["cooling"])
        self.assertNotIn("early_switch", row)

    def test_remaining_payload_marks_legacy_event_sample_without_deadlock(self):
        """旧 modelCaps 没 tokens 时回找事件样本，不能在状态锁里再拿同一把锁。"""
        self._chain({MODEL: [PAID]})
        self._margin(5)
        now = time.time()
        acc = _account("early-mark-legacy")
        acc.model_caps[MODEL] = {"at": now - 2 * HOUR, "reset": now - HOUR}
        _write_log([_usage_row(now - 1800, acc.uid, 45_000_000)])
        _write_event({
            "at": now - 2 * HOUR, "account": acc.uid, "model": MODEL,
            "realm": "intl", "reset": now - HOUR, "sample": 50_000_000,
        })
        _restart_fold()
        payload = P._remaining_payload(now=now, accounts=[acc])
        row = next(r for r in payload["rows"]
                   if r["uid"] == acc.uid and r["model"] == MODEL)
        self.assertEqual(row.get("early_switch", {}).get("target"), PAID)
        self.assertEqual(row["early_switch"]["threshold"], 45_000_000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
