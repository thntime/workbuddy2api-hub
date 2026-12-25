# -*- coding: utf-8 -*-
"""缺 cost_policy 的旧 Go/历史行按 realm 走专用估价口径。

覆盖：
  1. 缺 cost_policy 的 CodeArts chat 行，打开 CodeArts 估价后与同权
     codearts:unpriced 行同价；估价关着或模型未知仍 unknown；
  2. intl / cn / raccoon / quwork 的原有基线与金额不变（含真实形状的
     requested_model / unified_name 回退），未知模型仍 unknown；
  3. all-time / 单 realm / window 的聚合 cost_cny 跟着增加，analytics 同增；
  4. 带旧 stats_key 的持久化聚合缓存（旧 0）不会被采纳，自动重折出新金额。
"""
import json
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs

_TMP = isolated_data_dirs("wb-pricing-realm-fallback-")
USAGE_DIR = os.environ["WB_PROXY_USAGE_DIR"]
ACCOUNTS_DIR = os.environ["ACCOUNTS_DIR"]

import wb_pricing
import wb_proxy as P
import wb_settings

wb_pricing.set_data_dir(USAGE_DIR)
wb_pricing.set_settings_dir(ACCOUNTS_DIR)
P.ACCOUNTS_DIR = ACCOUNTS_DIR
P.USAGE_LOG = os.path.join(USAGE_DIR, "usage.jsonl")

_MODELS = ("deepseek-v4.1-flash", "kimi-k3", "glm-5.2")
_doc = wb_pricing.load_pricing()
_policies = []
_assignment = {}
for _model in _MODELS:
    _entry = (_doc.get("models") or {}).get(_model)
    if not _entry:
        continue
    _pid = "selftest-realm-" + _model
    _policy = {"id": _pid, "model": _model, "first_seen": 1.0,
               "currency": _entry.get("currency"), "unit": _entry.get("unit"),
               "or_id": _entry.get("or_id"), "flat": _entry.get("flat") or {}}
    if _entry.get("bands"):
        _policy["bands"] = _entry["bands"]
    _policies.append(_policy)
    _assignment[_model] = _pid

with open(wb_pricing.policies_path(), "w", encoding="utf-8") as _fh:
    for _policy in _policies:
        _fh.write(json.dumps(_policy, ensure_ascii=False) + "\n")
with open(wb_pricing.timeline_path(), "w", encoding="utf-8") as _fh:
    _fh.write(json.dumps({"at": 1.0, "policies": _assignment}, ensure_ascii=False) + "\n")
wb_pricing._file_key_cache.clear()
wb_pricing._file_cache.update({"key": None, "data": None})
wb_pricing._policies_cache.update({"key": None, "data": None})
wb_pricing._timeline_cache.update({"key": None, "data": None})

AT = 1_795_500_000.0
CODEARTS_MODEL = "deepseek-v4.1-flash-1017"


def _row(realm, model=CODEARTS_MODEL, **extra):
    row = {"model": model, "realm": realm, "at": AT, "kind": "chat",
           "outcome": "completed", "status": 200, "stream": False,
           "prompt_tokens": 1000, "cached_tokens": 0,
           "completion_tokens": 500, "total_tokens": 1500,
           "elapsed_ms": 1000, "account": "uid-legacy", "engine": "go"}
    row.update(extra)
    return row


def _clear_memory():
    P._usage_snap_state.clear()
    P._snap_cache.clear()
    P._analytics_state.clear()
    P._analytics_cache.clear()
    P._series_cache.clear()
    P._series_state.clear()
    P._perf_cache.clear()
    P._count_cache.clear()
    P._row_cost_memo.clear()
    P._row_cost_gen = None
    P._pricing_inputs_memo.clear()
    P._usage_cache_forget()
    P._usage_cache_progress.clear()
    P._usage_cache_checkpointed.clear()
    P._usage_cache_stats_written.clear()


def _clear_cache_files():
    for kind in P._USAGE_CACHE_KINDS:
        try:
            os.unlink(P._usage_cache_kind_path(kind))
        except OSError:
            pass


class RealmFallbackPricingTests(unittest.TestCase):
    def setUp(self):
        wb_settings.set_pricing_enabled(ACCOUNTS_DIR, True)
        wb_settings.set_codearts_pricing_estimate_enabled(ACCOUNTS_DIR, True)
        wb_settings.set_raccoon_pricing_estimate_enabled(ACCOUNTS_DIR, True)
        try:
            os.unlink(P.USAGE_LOG)
        except OSError:
            pass
        _clear_cache_files()
        _clear_memory()

    def test_legacy_codearts_go_row_equals_explicit_unpriced(self):
        explicit_row = dict(_row("codearts"), cost_policy="codearts:unpriced")
        legacy_row = _row("codearts")
        explicit = wb_pricing.cost_for_row(explicit_row)
        legacy = wb_pricing.cost_for_row(legacy_row)
        self.assertTrue(explicit["known"], explicit)
        self.assertGreater(explicit["cny"], 0)
        self.assertTrue(legacy["known"], legacy)
        self.assertAlmostEqual(legacy["cny"], explicit["cny"], places=12)
        self.assertEqual(legacy["source"], explicit["source"])
        # 兼容推断只发生在估价用的副本上，账本行不新增字段。
        self.assertNotIn("cost_policy", legacy_row)

    def test_legacy_codearts_unknown_or_estimate_off_stays_unknown(self):
        wb_settings.set_codearts_pricing_estimate_enabled(ACCOUNTS_DIR, False)
        off = wb_pricing.cost_for_row(_row("codearts"))
        self.assertFalse(off["known"])
        self.assertEqual(off["cny"], 0.0)

        wb_settings.set_codearts_pricing_estimate_enabled(ACCOUNTS_DIR, True)
        unknown = wb_pricing.cost_for_row(_row("codearts", "totally-unknown-xyz"))
        self.assertFalse(unknown["known"])
        self.assertEqual(unknown["cny"], 0.0)

    def test_other_realms_keep_their_priced_baseline(self):
        # 真实生产形状：intl/cn 同模型直接命中；raccoon/quwork 原名未定价，
        # 由 requested_model/unified_name 回退到 deepseek-v4.1-flash。
        cases = [
            _row("intl", "deepseek-v4.1-flash"),
            _row("cn", "deepseek-v4.1-flash"),
            _row("raccoon", "sn-deepseek-v4-1-flash-1214",
                 requested_model="deepseek-v4.1-flash",
                 unified_name="deepseek-v4.1-flash"),
            _row("quwork", "deepseek-flash",
                 requested_model="deepseek-v4.1-flash",
                 unified_name="deepseek-v4.1-flash"),
        ]
        for missing_row in cases:
            realm = missing_row["realm"]
            before = wb_pricing.cost_for_row(missing_row)
            self.assertTrue(before["known"], (realm, before))
            self.assertGreater(before["cny"], 0, (realm, before))
            # 与改口径前一致：同权显式 policy 行仍得到同一金额。
            if realm in ("codearts", "raccoon", "quwork"):
                explicit = wb_pricing.cost_for_row(
                    dict(missing_row, cost_policy=realm + ":unpriced"))
                self.assertTrue(explicit["known"], (realm, explicit))
                self.assertAlmostEqual(before["cny"], explicit["cny"], places=12)
            unknown = wb_pricing.cost_for_row(
                dict(missing_row, model="totally-unknown-xyz",
                     requested_model=None, unified_name=None))
            self.assertFalse(unknown["known"], (realm, unknown))

    def test_aggregate_cost_rises_for_all_realm_and_window(self):
        now = time.time() - 60
        row = _row("codearts", at=now, account="uid-go-codearts")
        with open(P.USAGE_LOG, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        expected = wb_pricing.cost_for_row(row)
        self.assertTrue(expected["known"])
        self.assertGreater(expected["cny"], 0)

        snap_all = P.usage_snapshot(realm="all", ttl=0, range="all")
        snap_realm = P.usage_snapshot(realm="codearts", ttl=0, range="all")
        snap_window = P.usage_snapshot(
            realm="all", ttl=0, range="custom", since=now - 5, until=now + 5)
        for label, snap in (("all", snap_all), ("realm", snap_realm),
                            ("window", snap_window)):
            self.assertAlmostEqual(snap["cost_cny"], expected["cny"], places=9,
                                   msg=label + " cost")
            self.assertEqual(snap["requests"], 1, label)

        analytics = P.compute_usage_analytics(
            ttl=0, range="custom", since=now - 5, until=now + 5)
        self.assertAlmostEqual(analytics["summary"]["all_time"]["cost_cny"],
                               expected["cny"], places=9)
        self.assertAlmostEqual(analytics["summary"]["window"]["cost_cny"],
                               expected["cny"], places=9)

    def test_stale_cached_zero_is_rejected_and_refolded(self):
        now = time.time() - 60
        row = _row("codearts", at=now, account="uid-go-codearts")
        with open(P.USAGE_LOG, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        expected = wb_pricing.cost_for_row(row)["cny"]
        self.assertGreater(expected, 0)

        with mock.patch.dict(os.environ, {
                "WB_USAGE_CACHE": "1", "WB_USAGE_CACHE_MIN_BYTES": "0",
                "WB_USAGE_CACHE_MIN_SECONDS": "0"}):
            first = P.usage_snapshot(realm="all", ttl=0, range="all")
            self.assertAlmostEqual(first["cost_cny"], expected, places=9)
            path = P._usage_cache_kind_path("snapshot")
            self.assertTrue(os.path.exists(path), "snapshot checkpoint not written")
            with open(path, encoding="utf-8") as fh:
                cache = json.load(fh)
            entry = next(e for e in cache["entries"] if e.get("realm") is None)
            self.assertEqual(entry["stats_key"],
                             P._pricing_stats_key(P._pricing_inputs()))
            # 模拟部署前留下的旧聚合缓存：口径版本是旧的、金额是旧的 0。
            entry["stats_key"] = "stale-before-realm-cost-policy"
            entry["snap"]["cost_cny"] = 0.0
            for bucket in (entry["snap"].get("by_model") or {}).values():
                bucket["cost_cny"] = 0.0
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(cache, fh, ensure_ascii=False)

            # 清内存 = 重启；旧 cache 文件还在。必须被拒并重算出新金额。
            _clear_memory()
            second = P.usage_snapshot(realm="all", ttl=0, range="all")
            self.assertGreater(second["cost_cny"], 0)
            self.assertAlmostEqual(second["cost_cny"], expected, places=9)
            self.assertNotEqual(second["cost_cny"], 0.0)

    def test_pricing_rules_revision_changes_board_rollup_signature(self):
        import wb_board_rollups
        state = {"generation": 0, "legacy": False}
        pricing = P._pricing_inputs(True)
        new_sig = json.loads(wb_board_rollups.signature(P, state, pricing))
        self.assertEqual(new_sig[2], P._pricing_stats_key(pricing))
        with mock.patch.object(wb_pricing, "PRICING_RULES_REVISION", 0):
            old_pricing = P._pricing_inputs(True)
            old_sig = json.loads(wb_board_rollups.signature(P, state, old_pricing))
        self.assertNotEqual(old_sig[2], new_sig[2])
        self.assertNotEqual(old_sig, new_sig)


if __name__ == "__main__":
    unittest.main(verbosity=2)
