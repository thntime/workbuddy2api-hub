# -*- coding: utf-8 -*-
"""QuWork 第五出口：账号、模型目录、思考开关与账号池的基础测试。"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
