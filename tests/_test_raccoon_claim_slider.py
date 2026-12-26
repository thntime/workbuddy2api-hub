# -*- coding: utf-8 -*-
"""Local fake-page tests for the Raccoon Aliyun-slider claim path.

The local HTTP server serves a synthetic page and a synthetic Aliyun SDK.  No
real upstream, credential or captcha is used.  Set WB_TEST_BROWSER_EXECUTABLE
to a Chromium binary when Playwright's bundled browser is not installed.
"""
import json
import os
import random
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROWSER_EXECUTABLE = os.environ.get("WB_TEST_BROWSER_EXECUTABLE", "")
sys.path.insert(0, os.path.join(ROOT, "backend"))

import wb_raccoon_claim_live as L  # noqa: E402

S = L  # slider helpers live in the whitelisted live module

try:  # CI images may not carry Playwright/Chromium.
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>fake raccoon</title></head>
<body><h1>fake work home</h1></body></html>"""

# 只实现本任务用到的 initAliyunCaptcha / getInstance / 弹窗 / 滑块 / 回调接口。
FAKE_SDK = r"""
(function () {
  let cfg = null;
  let solving = false;

  async function solve() {
    if (solving) return;
    solving = true;
    try {
      window.__fakeVerifyResult = await cfg.captchaVerifyCallback("fake-captcha-param");
    } catch (error) {
      window.__rc.error = String(error && error.message || error);
    }
    solving = false;
  }

  function ensureSlider() {
    if (document.getElementById("aliyunCaptcha-sliding-slider")) return;
    const wrapper = document.createElement("div");
    wrapper.id = "aliyunCaptcha-sliding-wrapper";
    wrapper.style.cssText = "position:fixed;left:80px;top:120px;width:320px;height:40px;background:#eee;z-index:2147483646";
    wrapper.innerHTML = '<div id="aliyunCaptcha-sliding-text-box" style="position:absolute;left:0;top:0;width:320px;height:40px">' +
      '<div id="aliyunCaptcha-sliding-slider" style="position:absolute;left:0;top:0;width:40px;height:40px;background:#777"></div>' +
      '</div>';
    document.body.appendChild(wrapper);
    const slider = document.getElementById("aliyunCaptcha-sliding-slider");
    let startX = null;
    let reachX = null;
    document.addEventListener("mousedown", function (event) {
      if (event.target === slider || slider.contains(event.target)) {
        startX = event.clientX;
        reachX = event.clientX;
      }
    }, true);
    document.addEventListener("mousemove", function (event) {
      if (startX !== null) reachX = Math.max(reachX, event.clientX);
    }, true);
    document.addEventListener("mouseup", function () {
      if (startX === null) return;
      const distance = reachX - startX;
      startX = null;
      if (distance >= 180) solve();
      else window.__fakeShortDrag = distance;
    }, true);
  }

  window.initAliyunCaptcha = function (config) {
    cfg = config;
    window.__fakeCaptchaConfig = {
      SceneId: config.SceneId, mode: config.mode,
      slideStyle: config.slideStyle, language: config.language
    };
    const button = document.querySelector(config.button);
    if (button) button.addEventListener("click", ensureSlider);
    config.getInstance({destroyCaptcha: function () {}, refresh: function () {}});
    return Promise.resolve({ok: true});
  };
})();
"""


class State:
    claim_state = "claimable"
    claim_code = 0
    requests = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, content_type, body):
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, value):
        self._send(200, "application/json", json.dumps(value))

    def do_GET(self):
        State.requests.append({"method": "GET", "path": self.path, "body": None})
        if self.path.startswith("/work/home"):
            self._send(200, "text/html; charset=utf-8", PAGE)
            return
        if self.path.startswith("/fake-sdk.js"):
            self._send(200, "application/javascript", FAKE_SDK)
            return
        if self.path == "/api/web/auth/v1/user_info":
            self._json({"code": 0, "data": {"id": "4242", "name": "Tester"}})
            return
        if self.path == "/api/web/office/v3/setting_info":
            self._json({"code": 0, "data": {
                "daily_point_claim": {"enabled": True, "status": State.claim_state, "points": 300},
                "available_points": 6300 if State.claim_state == "claimed" else 6000,
            }})
            return
        if self.path.startswith("/favicon.ico"):
            self._send(204, "text/plain", "")
            return
        self._json({"code": 404, "message": "not found"})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size).decode("utf-8")
        body = json.loads(raw) if raw else {}
        State.requests.append({"method": "POST", "path": self.path, "body": body})
        if self.path == "/api/web/points/v2/daily-claim/prepare":
            self._json({"code": 0, "data": {"claim_token": "claim-token-1", "points": 300}})
            return
        if self.path == "/api/web/points/v2/daily-claim":
            code = State.claim_code
            if code == 0:
                State.claim_state = "claimed"
                self._json({"code": 0, "data": {
                    "status": "claimed", "granted_points": 300, "available_points": 6300,
                }})
            elif code == 1000204:
                State.claim_state = "claimed"
                self._json({"code": 1000204, "biz_code": "POINTS_DAILY_CLAIM_ALREADY_CLAIMED",
                            "message": "already_claimed"})
            elif code == 1000205:
                self._json({"code": 1000205, "message": "processing"})
            else:
                self._json({"code": 1000201, "biz_code": "POINTS_DAILY_CLAIM_CAPTCHA_INVALID",
                            "message": "验证失败，请重新验证"})
            return
        self._json({"code": 404, "message": "not found"})


class TrajectoryTests(unittest.TestCase):
    def test_human_trajectory_overshoots_and_returns_to_end(self):
        points = S.human_trajectory(100.0, 100.0, 420.0, rng=random.Random(7))
        self.assertGreater(len(points), 50)
        self.assertGreater(max(p["x"] for p in points), 420.0)
        self.assertAlmostEqual(points[-1]["x"], 420.0, delta=3.0)
        self.assertGreater(max(p["y"] for p in points) - min(p["y"] for p in points), 1.0)
        self.assertTrue(all(p["delayMs"] >= 4 for p in points))


@unittest.skipUnless(HAS_PLAYWRIGHT, "Playwright 未安装（本机需真实浏览器跑假页）")
class SliderIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.origin = "http://127.0.0.1:%d" % cls.server.server_port
        cls.pw = sync_playwright().start()
        launch = {"headless": True}
        if BROWSER_EXECUTABLE:
            launch["executable_path"] = BROWSER_EXECUTABLE
        cls.browser = cls.pw.chromium.launch(**launch)
        cls.old_script = S.CAPTCHA_SCRIPT
        S.CAPTCHA_SCRIPT = cls.origin + "/fake-sdk.js"

    @classmethod
    def tearDownClass(cls):
        S.CAPTCHA_SCRIPT = cls.old_script
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)

    def setUp(self):
        State.claim_state = "claimable"
        State.claim_code = 0
        State.requests = []
        self.context = self.browser.new_context(
            viewport={"width": 1280, "height": 720}, locale="zh-CN")
        self.page = self.context.new_page()
        self.page.goto(self.origin + "/work/home", wait_until="domcontentloaded")

    def tearDown(self):
        self.context.close()

    def _session(self):
        return types.SimpleNamespace(page=self.page)

    def test_auto_claim_drags_slider_and_submits_once_inside_callback(self):
        result = S.auto_claim(self._session(), "synthetic-token", "claim-token-1")
        self.assertTrue(result["captchaVerified"], result)
        self.assertEqual(result["dragAttempts"], 1)
        self.assertEqual(result["claim"]["code"], 0)
        posts = [r for r in State.requests
                 if r["method"] == "POST" and r["path"].endswith("/daily-claim")]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["body"], {
            "claim_token": "claim-token-1", "captcha_param": "fake-captcha-param",
        })
        conf = self.page.evaluate("window.__fakeCaptchaConfig")
        self.assertEqual(conf["SceneId"], "1pkmy0x3")
        self.assertEqual(conf["mode"], "popup")
        self.assertEqual(conf["slideStyle"], {"width": 320, "height": 40})

    def test_run_profile_classifies_claimed_after_state_readback(self):
        acct = types.SimpleNamespace(uid="4242", access_token=lambda: "synthetic-token")
        fake = mock.patch.object(L, "make_session", side_effect=lambda *a, **kw: self._session())
        with fake:
            out, _ = L._run_profile("4242", acct, os.path.dirname(__file__), "", True,
                                    L.PROFILES[0], "/work/home")
        self.assertEqual(out["stage"], "claimed", out)
        self.assertTrue(out["captchaVerified"])
        self.assertEqual(out["after"]["status"], "claimed")

    def test_run_profile_turns_1000201_into_human_required(self):
        State.claim_code = 1000201
        acct = types.SimpleNamespace(uid="4242", access_token=lambda: "synthetic-token")
        with mock.patch.object(L, "make_session",
                               side_effect=lambda *a, **kw: self._session()):
            out, _ = L._run_profile("4242", acct, os.path.dirname(__file__), "", True,
                                    L.PROFILES[0], "/work/home")
        self.assertEqual(out["stage"], "human_required", out)
        self.assertEqual(out["claim"]["code"], 1000201)

    def test_run_profile_maps_1000204_to_already_claimed(self):
        State.claim_code = 1000204
        acct = types.SimpleNamespace(uid="4242", access_token=lambda: "synthetic-token")
        with mock.patch.object(L, "make_session",
                               side_effect=lambda *a, **kw: self._session()):
            out, _ = L._run_profile("4242", acct, os.path.dirname(__file__), "", True,
                                    L.PROFILES[0], "/work/home")
        self.assertEqual(out["stage"], "already_claimed", out)
        self.assertEqual(out["claim"]["code"], 1000204)

    def test_run_profile_maps_1000205_to_processing_without_retry(self):
        State.claim_code = 1000205
        acct = types.SimpleNamespace(uid="4242", access_token=lambda: "synthetic-token")
        with mock.patch.object(L, "make_session",
                               side_effect=lambda *a, **kw: self._session()):
            out, _ = L._run_profile("4242", acct, os.path.dirname(__file__), "", True,
                                    L.PROFILES[0], "/work/home")
        self.assertEqual(out["stage"], "processing", out)
        posts = [r for r in State.requests
                 if r["method"] == "POST" and r["path"].endswith("/daily-claim")]
        self.assertEqual(len(posts), 1)


class RunPlanTests(unittest.TestCase):
    def _run_with_stage(self, stage, extra=None):
        acct = types.SimpleNamespace(uid="4242", cool_until=0)
        calls = []
        def fake(uid, acct, profile_dir, executable, headless, shape, home_path, force=False):
            calls.append((shape["name"], force))
            out = {"profile": shape["name"], "stage": stage, "claim": {"code": extra}}
            if stage in ("claimed", "already_claimed"):
                out["captchaVerified"] = True
                out["after"] = {"status": "claimed"}
            return out, types.SimpleNamespace(close=lambda: None)
        with mock.patch.object(L, "load_account", return_value=({}, acct)), \
             mock.patch.object(L, "_run_profile", side_effect=fake), \
             mock.patch.object(L.time, "sleep", lambda *_: None):
            result = L.run("4242", "accounts", "profile", "chrome", True, False, "")
        return result, calls

    def test_plan_is_bounded_and_ordered_two_rounds_per_profile(self):
        result, calls = self._run_with_stage("human_required", 1000201)
        self.assertEqual([name for name, _ in calls], [
            "android-webview", "android-webview", "iphone-safari", "iphone-safari",
            "chrome-desktop", "chrome-desktop"])
        self.assertEqual(result["stage"], "human_required")
        self.assertEqual(len(result["attempts"]), 6)

    def test_unknown_or_processing_stops_without_replaying_other_profiles(self):
        for stage in ("unknown", "processing"):
            result, calls = self._run_with_stage(stage, None)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["stage"], stage)

    def test_success_stops_immediately_and_carries_captcha_flag(self):
        result, calls = self._run_with_stage("claimed", 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["stage"], "claimed")
        self.assertTrue(result["captchaVerified"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
