# -*- coding: utf-8 -*-
"""测试用的假 QuWork 上游（platform.quwork.cn + llm.quwork.cn + daily-reward）。

只监听 127.0.0.1；不碰真账号。
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_POINTS = "100.5"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send_json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        st = self.server.state
        st["requests"].append({"method": "GET", "path": self.path,
                               "auth": self.headers.get("Authorization", "")})
        if self.path == "/api/user/self":
            if st.get("fail_self"):
                return self._send_json({"success": False, "message": "fake self fail"}, 500)
            pe = st.get("points_entitlement") or {
                "total_points": st.get("credit", DEFAULT_POINTS),
                "limited_points": "10",
                "permanent_points": "90.5",
                "active_subscription": None,
            }
            self._send_json({"success": True, "data": {
                "id": st.get("uid", 123), "username": "quwork-tester",
                "displayName": "QuWork Tester",
                "points_entitlement": pe,
            }})
            return
        if self.path == "/api/user/latest-token":
            st["latest_token_calls"] += 1
            if st.get("fail_latest_token"):
                return self._send_json({"success": False, "message": "no key"}, 200)
            self._send_json({"success": True, "data": {"key": st.get("model_key", "sk-fake-quwork")}})
            return
        if self.path == "/api/user/refresh":
            st["refresh_calls"] += 1
            self._send_json({"success": True, "data": {
                "token": st.get("new_access_token", "access-refreshed"),
                "expire": int(time.time()) + 7200,
            }})
            return
        if self.path == "/api/user/daily-reward/status":
            st["status_calls"] += 1
            self._send_json({"success": True, "data": {
                "can_claim": bool(st.get("can_claim", True)),
                "claimed": bool(st.get("claimed", False)),
                "next_refresh_at": int(st.get("next_refresh_at") or (time.time() + 3600)),
                "consecutive_days": int(st.get("consecutive_days", 2)),
            }})
            return
        if self.path == "/v1/models":
            self._send_json({"object": "list", "data": [{"id": "deepseek-flash"}]})
            return
        self._send_json({"success": False, "message": "not found"}, 404)

    def do_POST(self):
        st = self.server.state
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {}
        st["requests"].append({"method": "POST", "path": self.path,
                               "auth": self.headers.get("Authorization", ""),
                               "body": body})
        if self.path == "/api/user/daily-reward/claim":
            st["claim_calls"] += 1
            if st.get("claim_fails"):
                self._send_json({"success": False, "message": "already taken"}, 200)
                return
            st["claimed"] = True
            st["can_claim"] = False
            st["consecutive_days"] = int(st.get("consecutive_days", 2)) + 1
            self._send_json({"success": True, "data": {
                "points": int(st.get("claim_points", 100)),
                "consecutive_days": st["consecutive_days"],
            }})
            return
        if self.path == "/v1/chat/completions":
            if st.get("fail_chat_status"):
                self._send_json({"error": {"message": "fake chat failure"}},
                                int(st["fail_chat_status"]))
                return
            st["chat_calls"] += 1
            st["last_chat_body"] = body
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self._write_chat_sse(body)
            return
        self._send_json({"success": False, "message": "not found"}, 404)

    def _write_chat_sse(self, body):
        st = self.server.state
        mode = st.get("chat_mode") or "text"
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
                 "completion_tokens_details": {"reasoning_tokens": 2},
                 "prompt_tokens_details": {"cached_tokens": 3}}
        frames = []
        if mode == "tool" and body.get("tools"):
            frames.append({"id": "chatcmpl-fake", "object": "chat.completion.chunk",
                           "created": 1, "model": body.get("model"),
                           "choices": [{"index": 0, "delta": {"tool_calls": [{
                               "index": 0, "id": "call_1", "type": "function",
                               "function": {"name": "get_time",
                                            "arguments": "{\"timezone\": \"Asia/Shanghai\"}"}}]},
                               "finish_reason": None}]})
            finish = "tool_calls"
        elif mode == "reasoning":
            frames.append({"id": "chatcmpl-fake", "object": "chat.completion.chunk",
                           "created": 1, "model": body.get("model"),
                           "choices": [{"index": 0, "delta": {"reasoning_content": "思考一下"},
                                        "finish_reason": None}]})
            frames.append({"id": "chatcmpl-fake", "object": "chat.completion.chunk",
                           "created": 1, "model": body.get("model"),
                           "choices": [{"index": 0, "delta": {"content": "答案"},
                                        "finish_reason": None}]})
            finish = "stop"
        else:
            frames.append({"id": "chatcmpl-fake", "object": "chat.completion.chunk",
                           "created": 1, "model": body.get("model"),
                           "choices": [{"index": 0, "delta": {"content": "你好，我是 QuWork。"},
                                        "finish_reason": None}]})
            finish = "stop"
        frames.append({"id": "chatcmpl-fake", "object": "chat.completion.chunk",
                       "created": 1, "model": body.get("model"),
                       "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                       "usage": usage})
        for frame in frames:
            self.wfile.write(("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def start_server():
    state = {
        "requests": [], "chat_calls": 0, "status_calls": 0, "claim_calls": 0,
        "refresh_calls": 0, "latest_token_calls": 0, "credit": DEFAULT_POINTS,
        "chat_mode": "text", "fail_chat_status": 0, "claim_fails": False,
        "can_claim": True, "claimed": False, "consecutive_days": 2,
        "last_chat_body": None,
    }
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.state = state
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state, "http://127.0.0.1:%d" % srv.server_address[1]


def stop_server(srv):
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass


def patch_quwork_module(mod, base):
    """把 wb_quwork 的三个上游基址指到假服务；返回恢复函数。"""
    old = (mod.ACCOUNT_BASE, mod.LLM_BASE, mod.DAILY_BASE, mod.DAILY_FALLBACK_BASE)
    mod.ACCOUNT_BASE = base
    mod.LLM_BASE = base
    mod.DAILY_BASE = base
    mod.DAILY_FALLBACK_BASE = base

    def restore():
        (mod.ACCOUNT_BASE, mod.LLM_BASE, mod.DAILY_BASE,
         mod.DAILY_FALLBACK_BASE) = old
    return restore
