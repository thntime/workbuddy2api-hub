# -*- coding: utf-8 -*-
"""QuWork 第五出口：账号、模型目录、思考开关与账号池的基础测试。"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-quwork-native-")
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


def _import(token, uid, llm="sk-fake-1", name="tester"):
    state["uid"] = uid
    return Q.import_credentials(Q.load_config(ACCOUNTS), {
        "version": 2,
        "session": {
            "accessToken": token,
            "llmToken": llm,
            "expiresAt": 4102444800000,
            "user": {"id": uid, "username": name},
        },
    })


def tearDownModule():
    restore()
    stop_server(srv)


class QuWorkNativeTests(unittest.TestCase):
    def setUp(self):
        _clear_accounts()
        Q.save_config(ACCOUNTS, {"enabled": False})
        state.update({"uid": 123, "credit": "100.5", "can_claim": True,
                      "claimed": False, "status_calls": 0, "claim_calls": 0,
                      "refresh_calls": 0, "latest_token_calls": 0,
                      "fail_self": False, "fail_latest_token": False,
                      "fail_chat_status": 0, "chat_mode": "text"})

    def test_default_off_and_twelve_models(self):
        cfg = Q.load_config(ACCOUNTS)
        self.assertIs(cfg["enabled"], False)
        self.assertFalse(Q.configured(ACCOUNTS))
        entries = Q.model_entries(cfg)
        self.assertEqual(len(entries), 12)
        ids = {e["id"] for e in entries}
        self.assertIn("deepseek-flash", ids)
        self.assertIn("MiniMax-M2.5", ids)
        deepseek = next(e for e in entries if e["id"] == "deepseek-flash")
        self.assertTrue(deepseek["supports_vision"])
        self.assertEqual(deepseek["context_window"], 1000000)

    def test_import_payload_and_pool(self):
        Q.save_config(ACCOUNTS, {"enabled": True})
        result = _import("access-a", 123)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["imported"]), 1)
        self.assertEqual(result["imported"][0]["uid"], "123")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        self.assertEqual(len(pool.accounts), 1)
        acct = pool.accounts[0]
        self.assertEqual(acct.uid, "123")
        self.assertEqual(acct.available_credits(), 100.5)
        self.assertIn("Bearer", state["requests"][0]["auth"])

    def test_second_account_and_rotation(self):
        Q.save_config(ACCOUNTS, {"enabled": True})
        _import("access-a", 123, llm="sk-a")
        _import("access-b", 456, llm="sk-b")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        self.assertEqual({a.uid for a in pool.accounts}, {"123", "456"})
        first = pool.pick(model="deepseek-flash")
        self.assertIsNotNone(first)
        self.assertTrue(pool.acquire(first))
        second = pool.pick(model="deepseek-flash")
        self.assertIsNotNone(second)
        self.assertNotEqual(first.uid, second.uid)
        pool.release(first)

    def test_thinking_fields(self):
        off = Q.build_chat_body({"model": "deepseek-flash", "messages": [],
                                 "reasoning_effort": "off"})
        self.assertEqual(off.get("thinking"), {"type": "disabled"})
        self.assertNotIn("reasoning_effort", off)
        high = Q.build_chat_body({"model": "qwen3.8-flash", "messages": [],
                                  "reasoning_effort": "high"})
        self.assertEqual(high.get("thinking"), {"type": "enabled"})
        self.assertEqual(high.get("reasoning_effort"), "high")
        glm = Q.build_chat_body({"model": "glm-5.3-flash", "messages": [],
                                 "reasoning_effort": "high"})
        self.assertEqual(glm.get("thinking"), {"type": "enabled"})
        self.assertNotIn("reasoning_effort", glm)
        kimi = Q.build_chat_body({"model": "kimi-k3", "messages": [],
                                  "reasoning_effort": "high"})
        self.assertNotIn("thinking", kimi)

    def test_web_headers_include_browser_ua(self):
        # quwork 的 istio 网关对没有浏览器 UA 的请求直接回 405 HTML。
        headers = Q._web_headers("tok")
        self.assertIn("Mozilla/5.0", headers["User-Agent"])
        self.assertEqual(headers["Authorization"], "Bearer tok")
        self.assertEqual(headers["X-QuWork-Chat-Version"], "1.0")

    def test_open_chat_stream(self):
        Q.save_config(ACCOUNTS, {"enabled": True})
        _import("access-a", 123)
        cfg = Q.load_config(ACCOUNTS)
        body = Q.build_chat_body({"model": "deepseek-flash",
                                  "messages": [{"role": "user", "content": "hi"}]}, cfg)
        stream, acct, model = Q.open_chat(cfg, body)
        try:
            chunks = list(stream)
        finally:
            stream.close()
        text = b"".join(chunks).decode("utf-8")
        self.assertIn("你好，我是 QuWork。", text)
        self.assertIn("usage", text)
        self.assertIn("[DONE]", text)
        self.assertEqual(state["chat_calls"], 1)
        self.assertTrue(state["last_chat_body"].get("stream"))
        self.assertEqual(acct.uid, "123")
        self.assertEqual(model, "deepseek-flash")

    def test_disabled_export_not_selectable(self):
        Q.save_config(ACCOUNTS, {"enabled": False})
        self.assertFalse(Q.configured_config(Q.load_config(ACCOUNTS)))

    def test_desktop_files_readonly_import(self):
        Q.save_config(ACCOUNTS, {"enabled": True})
        state["uid"] = 789
        holder = tempfile.mkdtemp(prefix="qw-desktop-")
        try:
            db_path = os.path.join(holder, "quwork-desktop.sqlite")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE auth_session (id INTEGER PRIMARY KEY, "
                         "session_json TEXT)")
            conn.execute("INSERT INTO auth_session(session_json) VALUES (?)", (
                json.dumps({"accessToken": "access-desktop",
                            "expiresAt": 4102444800000,
                            "user": {"id": 789, "username": "desk"}}),))
            conn.commit()
            conn.close()
            yaml_path = os.path.join(holder, ".credentials.yaml")
            with open(yaml_path, "w", encoding="utf-8") as fh:
                fh.write('QURIVS_LLM_API_KEY: "sk-desktop-key"\n')
            with open(db_path, "rb") as fh:
                before = fh.read()
            result = Q.desktop_import(Q.load_config(ACCOUNTS), [db_path, yaml_path])
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["imported"][0]["uid"], "789")
            with open(db_path, "rb") as fh:
                self.assertEqual(fh.read(), before)
            acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("789")
            self.assertEqual(acct.llm_token(), "sk-desktop-key")
        finally:
            shutil.rmtree(holder, ignore_errors=True)


class QuWorkLoginTests(unittest.TestCase):
    """网页直接登录：手机号+短信验证码 / 微信扫码的长轮询状态机。"""

    def setUp(self):
        _clear_accounts()
        Q.save_config(ACCOUNTS, {"enabled": True})
        state.update({
            "uid": 456, "credit": "66.5", "sms_code": "2468", "sms_calls": 0,
            "phone_login_calls": 0, "wechat_authorize_calls": 0,
            "wechat_exchange_calls": 0, "wechat_poll_queries": [],
            "wechat_poll_sequence": [], "wechat_ticket": "ticket-123",
            "wechat_state": "", "wechat_need_bind": False,
            "wechat_bind_token": "wechat-bind-token",
        })
        state.pop("wechat_bind_required", None)
        state.pop("wechat_exchange_fail", None)
        state.pop("wechat_relay_error", None)
        with Q._WECHAT_LOGINS_LOCK:
            Q._WECHAT_LOGINS.clear()

    def tearDown(self):
        with Q._WECHAT_LOGINS_LOCK:
            Q._WECHAT_LOGINS.clear()
        # 旧的 QuWorkNativeTests 假定 requests[0] 是它自己触发的首次上游请求。
        state["requests"].clear()

    def test_phone_code_login_creates_account(self):
        sent = Q.send_login_code({"phone": "13800000000"})
        self.assertTrue(sent["ok"])
        self.assertEqual(state["sms_calls"], 1)
        self.assertEqual(state["last_sms_body"],
                         {"phone": "13800000000", "type": "login"})

        result = Q.phone_login(Q.load_config(ACCOUNTS), {
            "phone": "13800000000", "verification_code": "2468"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["account"]["uid"], "456")
        body = state["last_phone_login_body"]
        self.assertEqual(body["platform"], "qurvis")
        self.assertEqual(body["channelId"], "quwork_chat")
        self.assertEqual(body["verification_code"], "2468")
        self.assertRegex(body["device_identifier"], r"^[0-9a-f]{64}$")
        self.assertNotIn("wechat_token", body)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("456")
        self.assertIsNotNone(acct)
        self.assertEqual(acct.llm_token(), "sk-login-llm")
        self.assertEqual(acct.nickname, "QuWork Tester")
        self.assertEqual(acct.auth.get("login_method"), "phone")

    def test_phone_bad_code_reports_business_error_without_account(self):
        Q.send_login_code({"phone": "13800000000"})
        with self.assertRaises(Q.QuWorkBadRequest) as caught:
            Q.phone_login(Q.load_config(ACCOUNTS), {
                "phone": "13800000000", "verification_code": "0000"})
        self.assertIn("验证码错误", str(caught.exception))
        self.assertEqual(len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts), 0)

    def test_phone_validate_before_calling_upstream(self):
        with self.assertRaises(Q.QuWorkBadRequest):
            Q.send_login_code({"phone": "123"})
        self.assertEqual(state["sms_calls"], 0)
        with self.assertRaises(Q.QuWorkBadRequest):
            Q.phone_login(Q.load_config(ACCOUNTS), {
                "phone": "13800000000", "verification_code": "x"})
        self.assertEqual(state["phone_login_calls"], 0)

    def test_wechat_qr_poll_then_login_and_import(self):
        state["wechat_poll_sequence"] = [
            {"errcode": 408}, {"errcode": 404},
            {"errcode": 405, "code": "wx-code-1"},
        ]
        cfg = Q.load_config(ACCOUNTS)
        started = Q.wechat_login_start(cfg)
        sid = started["session_id"]
        self.assertEqual(started["status"], "pending")
        self.assertTrue(started["qr_image_url"].endswith("wb-fake-wechat-uuid"))
        self.assertEqual(state["wechat_authorize_calls"], 1)
        self.assertEqual(len(state["wechat_state"]), 32)
        self.assertEqual(state["wechat_authorize_params"]["appid"],
                         Q.LOGIN_WECHAT_APP_ID)
        self.assertTrue(state["wechat_authorize_params"]["redirect_uri"]
                        .startswith(base))

        first = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(first["status"], "pending")
        second = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(second["status"], "scanned")
        done = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(done["status"], "success")
        self.assertEqual(done["account"]["uid"], "456")
        self.assertEqual(state["wechat_exchange_calls"], 1)
        self.assertEqual(state["wechat_relay_params"]["code"], "wx-code-1")
        self.assertEqual(state["last_wechat_exchange_body"]["ticket"], "ticket-123")
        self.assertEqual(state["last_wechat_exchange_body"]["channelId"], "quwork_chat")
        self.assertEqual(state["last_wechat_exchange_body"]["state"],
                         state["wechat_state"])
        public = json.dumps(done, ensure_ascii=False)
        self.assertNotIn("access-login-wechat", public)
        self.assertNotIn("wechat-token", public)
        self.assertEqual(len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts), 1)
        # 成功后的重复 poll 不再打微信/换票接口。
        again = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(again["status"], "success")
        self.assertEqual(state["wechat_exchange_calls"], 1)

    def test_wechat_need_bind_then_phone_binds_wechat(self):
        state["wechat_need_bind"] = True
        state["wechat_bind_required"] = "wechat-bind-token"
        state["wechat_poll_sequence"] = [{"errcode": 405, "code": "wx-code-bind"}]
        cfg = Q.load_config(ACCOUNTS)
        sid = Q.wechat_login_start(cfg)["session_id"]
        pending = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(pending["status"], "need_bind")
        self.assertNotIn("wechat_token", json.dumps(pending))
        self.assertEqual(len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts), 0)
        Q.send_login_code({"phone": "13800000000"})
        done = Q.phone_login(cfg, {
            "phone": "13800000000", "verification_code": "2468",
            "wechat_session_id": sid})
        self.assertTrue(done["ok"])
        self.assertEqual(state["last_phone_login_body"]["wechat_token"],
                         "wechat-bind-token")
        self.assertEqual(len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts), 1)
        self.assertEqual(Q.wechat_login_poll(cfg, {"session_id": sid})["status"],
                         "success")

    def test_wechat_bad_code_and_missing_session(self):
        state["wechat_poll_sequence"] = [{"errcode": 405, "code": "wx-code-bad"}]
        state["wechat_exchange_fail"] = True
        cfg = Q.load_config(ACCOUNTS)
        sid = Q.wechat_login_start(cfg)["session_id"]
        result = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(result["status"], "error")
        self.assertIn("fake exchange fail", result["message"])
        self.assertEqual(len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts), 0)
        with self.assertRaises(Q.QuWorkNotFound):
            Q.wechat_login_poll(cfg, {"session_id": "no-such-session"})

    def test_wechat_expires_when_not_scanned(self):
        state["wechat_poll_sequence"] = []
        cfg = Q.load_config(ACCOUNTS)
        sid = Q.wechat_login_start(cfg)["session_id"]
        with Q._WECHAT_LOGINS_LOCK:
            Q._WECHAT_LOGINS[sid]["expires_at"] = time.time() - 1
        result = Q.wechat_login_poll(cfg, {"session_id": sid})
        self.assertEqual(result["status"], "expired")


if __name__ == "__main__":
    unittest.main(verbosity=2)
