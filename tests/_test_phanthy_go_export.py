# -*- coding: utf-8 -*-
"""Go managed-policy 的 Phanthy 凭据投影与 20 条目录测试。"""
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-phanthy-go-export-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]

import wb_codearts  # noqa: E402
import wb_deep_providers  # noqa: E402
import wb_embeddings  # noqa: E402
import wb_phanthy as P  # noqa: E402
import wb_raccoon  # noqa: E402
import wb_settings  # noqa: E402

MODEL_IDS = [
    "deepseek-v4.1-flash-1017", "deepseek-v4.1-flash-1214", "glm-5.3",
    "glm-5.3-flash", "glm-5.4", "kimi-k2.7-code", "kimi-k3", "kimi-k3.1-pro",
    "Phai-A1", "Phana-5.2f", "Phana-5.5o", "Phana-5.5s", "Phano-6.1s",
    "Phano-6.2a", "Phano-6.2s", "Phano-6.3a", "Phano-6a", "Phanthy-fast",
    "Phanthy-pro", "Phanthy-ultra",
]

SIGNING_KEYS = {
    "identity_seed", "device_seed", "inference_seed", "identity_public",
    "device_public", "inference_public", "installation_id", "account_scope",
    "registered_at", "inference_token", "inference_expires_at",
    "access_expires_at", "refresh_token",
}


class PhanthyGoExport(unittest.TestCase):
    def setUp(self):
        P.invalidate_pool(ACCOUNTS)
        wb_settings.save(ACCOUNTS, {"phanthy": {"enabled": True, "max_concurrent": 3}})
        doc = P._new_account_doc(
            {"access_token": "access-fixture", "refresh_token": "refresh-fixture",
             "expires_at": time.time() + 3600},
            {"scope": "ph-go-1", "name": "Phanthy Go", "email": "go@example.invalid"})
        doc.update({
            "registered_at": time.time() - 100,
            "inference_token": "inference-fixture",
            "inference_expires_at": time.time() + 3600,
            "weight": 7,
        })
        P.save_auth(ACCOUNTS, doc)
        cache = {
            "schema_version": 1,
            "fetched_at": int(time.time()),
            "default_model": "Phanthy-fast",
            "models": [{"id": mid, "label": mid, "context_window": 131072,
                        "max_output_tokens": 16000, "input_modalities": ["text"]}
                       for mid in MODEL_IDS],
        }
        normalized = P._normalize_catalog(cache)
        self.assertIsNotNone(normalized)
        with open(P._catalog_cache_path(ACCOUNTS), "w", encoding="utf-8") as fh:
            json.dump(normalized, fh)
        self.doc = doc
        self.p = SimpleNamespace(
            ACCOUNTS_DIR=ACCOUNTS, wb_codearts=wb_codearts, wb_raccoon=wb_raccoon,
            wb_phanthy=P, wb_settings=wb_settings, wb_embeddings=wb_embeddings,
            POOL=SimpleNamespace(accounts=[]), restriction_hold_remaining=lambda realm: 0,
            pinned_account=lambda: None, _representative_text_scope=lambda: "text",
            apply_daily_guards=Mock(), apply_reserve_credits=Mock())

    def rows(self):
        return {row["uid"]: row for row in wb_deep_providers.accounts(self.p)
                if row.get("realm") == "phanthy"}

    def test_projection_has_all_20_models_and_only_signing_state(self):
        row = self.rows()["ph-go-1"]
        self.assertEqual(row["realm"], "phanthy")
        self.assertEqual(row["url"], P.BASE.rstrip("/") + P.CHAT_PATH)
        self.assertEqual(row["headers"], {"Authorization": "Bearer access-fixture"})
        self.assertEqual(row["models"], MODEL_IDS)
        self.assertEqual(len(row["models"]), 20)
        self.assertEqual(row["expires"], 0)
        self.assertEqual(row["max_concurrent"], 3)
        self.assertEqual(row["weight"], 7)
        self.assertEqual(set(row["signing"]), SIGNING_KEYS)
        self.assertNotIn("access_token", row["signing"])
        self.assertEqual(row["signing"]["identity_seed"], self.doc["identity_seed"])
        self.assertEqual(row["signing"]["access_expires_at"],
                         str(int(self.doc["expires_at"])))
        self.assertEqual(row["signing"]["inference_expires_at"],
                         str(int(self.doc["inference_expires_at"])))
        self.assertEqual(row["signing"]["refresh_token"], "refresh-fixture")
        self.assertNotIn("last_error", json.dumps(row))
        self.assertNotIn("email", json.dumps(row))
        # The old auth["models"] list has only the 14 static ids; the cache,
        # not that stale list, must determine the published Go catalog.
        acct = P.pool_for(ACCOUNTS, trigger_auto=False).accounts[0]
        self.assertEqual(len(acct.models), 14)

    def test_disabled_missing_signing_and_disabled_exit_are_not_published(self):
        disabled = dict(self.doc)
        disabled["manual_disabled"] = True
        P.save_auth(ACCOUNTS, disabled)
        P.invalidate_pool(ACCOUNTS)
        self.assertEqual(self.rows(), {})
        broken = dict(self.doc)
        broken["identity_seed"] = ""
        P.save_auth(ACCOUNTS, broken)
        P.invalidate_pool(ACCOUNTS)
        self.assertEqual(self.rows(), {})
        good = dict(broken)
        good["identity_seed"] = self.doc["identity_seed"]
        P.save_auth(ACCOUNTS, good)
        P.invalidate_pool(ACCOUNTS)
        wb_settings.save(ACCOUNTS, {"phanthy": {"enabled": False}})
        P.invalidate_pool(ACCOUNTS)
        self.assertEqual(self.rows(), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
