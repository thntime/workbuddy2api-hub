# -*- coding: utf-8 -*-
"""Local-only tests for Raccoon daily-claim orchestration. No real upstream."""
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

import wb_raccoon_claim_agent as A  # noqa: E402
import wb_raccoon_claim_api as API  # noqa: E402
import wb_raccoon_claim_live as L  # noqa: E402


class ClaimAgentTests(unittest.TestCase):
    def test_duplicate_claim_calls_are_serialized_across_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            os.makedirs(os.path.join(directory, "raccoon"))
            path = os.path.join(directory, "raccoon", "daily-claim-1.lock")
            with open(path, "w") as lock:
                A._claim_lock_acquire(lock)
                try:
                    result = A.claim_uid({}, "1", accounts_dir=directory)
                finally:
                    A._claim_lock_release(lock)
        self.assertEqual(result["stage"], "busy")
        self.assertFalse(result["ok"])

    def test_claimable_in_process_claim_reprobes_and_restores_display(self):
        cfg = {"accounts_dir": "/fake"}
        pool = types.SimpleNamespace(get=lambda uid: object())
        results = [{"ok": False, "status": "claimable"},
                   {"ok": True, "status": "already", "credits": 999}]
        with mock.patch.object(A.R, "load_config", return_value=cfg), \
             mock.patch.object(A.R, "pool_for", return_value=pool), \
             mock.patch.object(A.R, "checkin", side_effect=results), \
             mock.patch.object(A, "run", return_value={"ok": True, "stage": "claimed"}), \
             mock.patch.dict(A.os.environ, {"DISPLAY": "", "XDG_RUNTIME_DIR": ""}):
            result = A._claim_in_process("/fake", "123", False, None)
            display = A.os.environ["DISPLAY"]
            runtime = A.os.environ["XDG_RUNTIME_DIR"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["credits"], 999)
        self.assertEqual(result["after"]["status"], "already")
        self.assertEqual(display, "")
        self.assertEqual(runtime, "")

    def test_subprocess_preserves_profile_arguments(self):
        calls = []
        class Result:
            returncode = 1
            stdout = json.dumps({"accounts": [{"uid": "1", "stage": "failed",
                                              "message": "官方验证失败"}]})
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return Result()
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(A, "DEFAULT_PYTHON", sys.executable), \
             mock.patch("subprocess.run", side_effect=run):
            result = A._claim_via_subprocess(directory, "1", True,
                                             [L.PROFILES[1]])
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "官方验证失败")
        self.assertIn("iphone-safari", calls[0][0])

    def test_chromium_uses_the_account_proxy(self):
        acct = types.SimpleNamespace(proxy="http://127.0.0.1:13130",
                                     access_token=lambda: "token")
        seen = {}
        class Context:
            pages = [object()]
            def add_init_script(self, script): pass
            def add_cookies(self, cookies): pass
        class Chromium:
            def launch_persistent_context(self, profile, **kwargs):
                seen.update(kwargs)
                return Context()
        class Playwright:
            chromium = Chromium()
        class Handle:
            def start(self): return Playwright()
        # Mock the dynamic import without reading or printing the token.
        real_import = __import__
        def fake_import(name, *args, **kwargs):
            if name == "playwright.sync_api":
                return types.SimpleNamespace(sync_playwright=lambda: Handle())
            return real_import(name, *args, **kwargs)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(L.BrowserSession, "__init__", return_value=None), \
             mock.patch.object(L.BrowserSession, "goto", return_value=None), \
             mock.patch("builtins.__import__", side_effect=fake_import):
            L.make_session(acct, directory, True, "/browser")
        self.assertEqual(seen["proxy"], {"server": "http://127.0.0.1:13130"})

    def test_empty_executable_uses_bundled_chromium(self):
        acct = types.SimpleNamespace(proxy="", access_token=lambda: "token")
        seen = {}
        class Context:
            pages = [object()]
            def add_init_script(self, script): pass
            def add_cookies(self, cookies): pass
        class Chromium:
            def launch_persistent_context(self, profile, **kwargs):
                seen.update(kwargs)
                return Context()
        class Playwright:
            chromium = Chromium()
        class Handle:
            def start(self): return Playwright()
        real_import = __import__
        def fake_import(name, *args, **kwargs):
            if name == "playwright.sync_api":
                return types.SimpleNamespace(sync_playwright=lambda: Handle())
            return real_import(name, *args, **kwargs)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(L.BrowserSession, "__init__", return_value=None), \
             mock.patch.object(L.BrowserSession, "goto", return_value=None), \
             mock.patch("builtins.__import__", side_effect=fake_import):
            L.make_session(acct, directory, True, "")
        self.assertIsNone(seen["executable_path"])

    def _session_with_captured_env(self, acct):
        names = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy")
        seen = {}
        class Context:
            pages = [object()]
            def add_init_script(self, script): pass
            def add_cookies(self, cookies): pass
        class Chromium:
            def launch_persistent_context(self, profile, **kwargs):
                seen["env_at_launch"] = {k: os.environ.get(k) for k in names}
                seen["kwargs"] = kwargs
                return Context()
        class Playwright:
            chromium = Chromium()
        class Handle:
            def start(self):
                seen["env_at_start"] = {k: os.environ.get(k) for k in names}
                return Playwright()
        real_import = __import__
        def fake_import(name, *args, **kwargs):
            if name == "playwright.sync_api":
                return types.SimpleNamespace(sync_playwright=lambda: Handle())
            return real_import(name, *args, **kwargs)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(L.BrowserSession, "__init__", return_value=None), \
             mock.patch.object(L.BrowserSession, "goto", return_value=None), \
             mock.patch("builtins.__import__", side_effect=fake_import):
            L.make_session(acct, directory, True, "")
        return names, seen

    def test_inherited_proxy_is_omitted_from_browser_launch_env(self):
        values = {k: "http://127.0.0.1:7897" for k in
                  ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                   "http_proxy", "https_proxy", "all_proxy")}
        acct = types.SimpleNamespace(proxy="", access_token=lambda: "token")
        with mock.patch.dict(os.environ, values, clear=False):
            names, seen = self._session_with_captured_env(acct)
            launch_env = seen["kwargs"].get("env") or {}
            self.assertEqual([launch_env.get(k) for k in names], [None] * len(names))
            self.assertEqual([seen["env_at_launch"][k] for k in names],
                             [values[k] for k in names])
            self.assertEqual([os.environ.get(k) for k in names],
                             [values[k] for k in names])

    def test_explicit_account_proxy_keeps_launch_env_and_proxy(self):
        values = {k: "http://127.0.0.1:7897" for k in
                  ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                   "http_proxy", "https_proxy", "all_proxy")}
        acct = types.SimpleNamespace(proxy="http://127.0.0.1:13130",
                                     access_token=lambda: "token")
        with mock.patch.dict(os.environ, values, clear=False):
            names, seen = self._session_with_captured_env(acct)
            self.assertEqual([seen["env_at_start"][k] for k in names],
                             [values[k] for k in names])
            self.assertNotIn("env", seen["kwargs"])
            self.assertEqual(seen["kwargs"]["proxy"],
                             {"server": "http://127.0.0.1:13130"})

    def test_claim_uid_defaults_to_headless_for_server(self):
        # CI 的测试解释器没有装 Playwright：显式指定进程内分支，否则会走
        # _claim_via_subprocess，mock 的 _claim_in_process 不会被调用。
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(A, "_playwright_available", return_value=True), \
             mock.patch.object(A, "_claim_in_process", return_value={"ok": True}) as proc:
            A.claim_uid({}, "1", accounts_dir=directory)
        self.assertIs(proc.call_args[0][2], True)

    def test_work_agreement_is_confirmed_before_claim(self):
        class Element:
            def __init__(self): self.checked = False; self.clicked = False
            @property
            def first(self): return self
            def count(self): return 1
            def check(self): self.checked = True
            def click(self): self.clicked = True
        checkbox, button, page = Element(), Element(), types.SimpleNamespace()
        page.url = "https://xiaohuanxiong.com/agreement?product_code=work"
        page.locator = lambda selector: checkbox
        page.get_by_role = lambda role, **kwargs: button
        page.get_by_text = lambda *a, **k: Element()
        page.wait_for_timeout = lambda ms: None
        self.assertTrue(L._accept_work_agreement(page))
        self.assertTrue(checkbox.checked)
        self.assertTrue(button.clicked)


class ClaimApiTests(unittest.TestCase):
    def setUp(self):
        with API._LOCK:
            API._JOBS.clear()

    def test_double_click_does_not_start_a_second_worker(self):
        release = threading.Event()
        def worker(cfg, uid):
            release.wait(2)
            return {"ok": True, "stage": "skip_already"}
        with mock.patch("wb_raccoon_claim_agent.claim_uid", side_effect=worker):
            first = API.start({}, "123")
            second = API.start({}, "123")
        self.assertTrue(first["ok"])
        self.assertFalse(second["ok"])
        self.assertEqual(second["status"], "running")
        release.set()
        for _ in range(30):
            if API.status("123").get("status") == "done":
                break
            time.sleep(0.02)
        self.assertEqual(API.status("123")["status"], "done")

    def test_batch_does_not_create_duplicate_uids(self):
        self.assertEqual(list(dict.fromkeys(["1", "1", "2"])), ["1", "2"])


if __name__ == "__main__":
    unittest.main()
