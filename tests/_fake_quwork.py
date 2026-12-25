# -*- coding: utf-8 -*-
"""测试用的假 QuWork 上游（platform.quwork.cn + llm.quwork.cn + daily-reward）。

只监听 127.0.0.1；不碰真账号。
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote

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
        path_only, _, query = self.path.partition("?")
        if path_only == "/wechat/authorize":
            params = dict(parse_qsl(query))
            st["wechat_authorize_calls"] = st.get("wechat_authorize_calls", 0) + 1
            st["wechat_state"] = params.get("state", "")
            st["wechat_authorize_params"] = params
            uuid = st.get("wechat_uuid", "wb-fake-wechat-uuid")
            page = ("<html><script>// long.open.weixin.qq.com/connect/l/qrconnect"
                    "?uuid=" + uuid + "\n</script></html>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if path_only == "/wechat/longpoll":
            params = dict(parse_qsl(query))
            st.setdefault("wechat_poll_queries", []).append(params)
            sequence = st.setdefault("wechat_poll_sequence", [])
            item = sequence.pop(0) if sequence else {"errcode": 408}
            code = int(item.get("errcode", 408))
            wx_code = str(item.get("code", ""))
            text = ("window.wx_errcode=%d;window.wx_code='%s';" % (
                code, wx_code.replace("'", "\\'"))).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)
            return
        if path_only == "/wechat/relay":
            params = dict(parse_qsl(query))
            st["wechat_relay_calls"] = st.get("wechat_relay_calls", 0) + 1
            st["wechat_relay_params"] = params
            ticket = st.get("wechat_ticket", "ticket-123")
            loc = ("https://quwork.cn/chat/auth/wechat/callback#ticket="
                   + quote(ticket, safe="") + "&state=" + quote(params.get("state", ""), safe=""))
            if st.get("wechat_relay_error"):
                loc = ("https://quwork.cn/chat/auth/wechat/callback#error="
                       + quote(str(st["wechat_relay_error"]), safe="")
                       + "&state=" + quote(params.get("state", ""), safe=""))
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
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
        if path_only == "/api/log/self/usage":
            st["usage_calls"] = st.get("usage_calls", 0) + 1
            if st.get("fail_usage"):
                return self._send_json({"success": False, "message": "fake usage fail"}, 500)
            params = dict(parse_qsl(query))
            try:
                typ = int(float(params.get("type") or 0))
                page = max(1, int(float(params.get("page") or 1)))
                page_size = max(1, min(100, int(float(params.get("page_size") or 50))))
                start = int(float(params.get("start_timestamp") or 0))
                end = int(float(params.get("end_timestamp") or 0))
            except (TypeError, ValueError):
                return self._send_json({"success": False, "message": "bad usage params"}, 400)
            rows = list(st.get("usage_items") or [])
            if typ:
                rows = [row for row in rows if int(row.get("type") or 0) == typ]
            if start:
                rows = [row for row in rows if int(row.get("created_at") or 0) >= start]
            if end:
                rows = [row for row in rows if int(row.get("created_at") or 0) <= end]
            start = (page - 1) * page_size
            page_items = rows[start:start + page_size]
            self._send_json({"success": True, "message": "", "data": {
                "items": page_items, "type": typ, "page": page,
                "page_size": page_size, "total": len(rows),
                "has_more": start + len(page_items) < len(rows),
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
        content_type = self.headers.get("Content-Type", "")
        if "application/x-www-form-urlencoded" in content_type:
            body = dict(parse_qsl(raw.decode("utf-8", "replace")))
        else:
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                body = {}
        st["requests"].append({"method": "POST", "path": self.path,
                               "auth": self.headers.get("Authorization", ""),
                               "body": body})
        path_only = self.path.partition("?")[0]
        if path_only == "/api/sendVerifyCode":
            st["sms_calls"] = st.get("sms_calls", 0) + 1
            st["last_sms_body"] = body
            if st.get("send_code_fail"):
                self._send_json({"success": False, "message": "fake send code fail"}, 200)
                return
            self._send_json({"success": True, "message": "验证码发送成功", "data": None})
            return
        if path_only == "/api/user/client/login":
            st["phone_login_calls"] = st.get("phone_login_calls", 0) + 1
            st["last_phone_login_body"] = body
            if st.get("phone_login_fail"):
                self._send_json({"success": False, "message": "fake phone login fail"}, 200)
                return
            if body.get("verification_code") != st.get("sms_code", "2468"):
                self._send_json({"success": False, "message": "验证码错误或已过期"}, 200)
                return
            if str(st.get("wechat_bind_required", "")) and (
                    body.get("wechat_token") != st["wechat_bind_required"]):
                self._send_json({"success": False, "message": "微信绑定校验失败"}, 200)
                return
            user = {
                "id": st.get("uid", 123), "username": "quwork-tester",
                "phone": st.get("login_phone", "13800000000"),
                "display_name": "QuWork Tester", "wechat_id": st.get("wechat_id", ""),
            }
            self._send_json({"success": True, "message": "", "data": {
                "expire": int(time.time()) + 7200, "is_new": False,
                "llm_token": st.get("login_llm_token", "sk-login-llm"),
                "token": st.get("login_access_token", "access-login-phone"),
                "user": user,
            }})
            return
        if path_only == "/api/oauth/wechat/share/exchange":
            st["wechat_exchange_calls"] = st.get("wechat_exchange_calls", 0) + 1
            st["last_wechat_exchange_body"] = body
            if st.get("wechat_exchange_fail"):
                self._send_json({"success": False, "message": "fake exchange fail"}, 200)
                return
            if body.get("ticket") != st.get("wechat_ticket", "ticket-123"):
                self._send_json({"success": False, "message": "微信登录票据无效"}, 200)
                return
            if body.get("state") != st.get("wechat_state", body.get("state")):
                self._send_json({"success": False, "message": "state 不匹配"}, 200)
                return
            if st.get("wechat_need_bind"):
                self._send_json({"success": True, "message": "", "data": {
                    "bind_type": "need_bind",
                    "wechat_token": st.get("wechat_bind_token", "wechat-bind-token"),
                }})
                return
            user = {"id": st.get("uid", 123), "username": "quwork-tester",
                    "phone": st.get("login_phone", "13800000000"),
                    "display_name": "QuWork Tester"}
            self._send_json({"success": True, "message": "", "data": {
                "expire": int(time.time()) + 7200, "llm_token": "sk-login-wechat",
                "token": "access-login-wechat", "user": user,
            }})
            return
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
        "sms_code": "2468", "sms_calls": 0, "phone_login_calls": 0,
        "wechat_state": "", "wechat_exchange_calls": 0, "wechat_authorize_calls": 0,
        "wechat_ticket": "ticket-123", "wechat_poll_sequence": [],
        "usage_calls": 0, "usage_items": [
            {"id": 3, "created_at": 1798161954, "type": 2, "points": "0.23", "model_name": "deepseek-flash"},
            {"id": 2, "created_at": 1798128118, "type": 1, "points": "100", "model_name": ""},
            {"id": 1, "created_at": 1798041711, "type": 6, "points": "0.5", "model_name": ""},
        ],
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
    """把 wb_quwork 的账号 / LLM / 签到 / 微信登录上游基址指到假服务；返回恢复函数。"""
    # wb_quwork 包化后，基址常量按归属散在 facade / transport /（后续的）
    # 业务子模块里；测试仍按旧用法 patch facade，这里把同一份值同步给所有
    # 「真正拥有该常量」的已加载模块，restore 时逐个还原。
    base_attrs = ("ACCOUNT_BASE", "LLM_BASE", "DAILY_BASE", "DAILY_FALLBACK_BASE")
    login_attrs = ("LOGIN_WECHAT_AUTH_URL", "LOGIN_WECHAT_QRCODE_URL",
                   "LOGIN_WECHAT_LONGPOLL_URL", "LOGIN_WECHAT_REDIRECT_URI")
    owners = [mod]
    for name in ("transport", "accounts", "rewards", "chat", "login"):
        sub = getattr(mod, name, None)
        if sub is not None and sub is not mod:
            owners.append(sub)
    saved = []
    seen = set()
    for owner in owners:
        for attr in base_attrs:
            if hasattr(owner, attr):
                key = (id(owner), attr)
                if key not in seen:
                    seen.add(key)
                    saved.append((owner, attr, getattr(owner, attr)))
                    setattr(owner, attr, base)
    login_values = {
        "LOGIN_WECHAT_AUTH_URL": base + "/wechat/authorize",
        "LOGIN_WECHAT_QRCODE_URL": base + "/wechat/qrcode/",
        "LOGIN_WECHAT_LONGPOLL_URL": base + "/wechat/longpoll",
        "LOGIN_WECHAT_REDIRECT_URI": base + "/wechat/relay",
    }
    for attr in login_attrs:
        for owner in owners:
            if hasattr(owner, attr):
                key = (id(owner), attr)
                if key not in seen:
                    seen.add(key)
                    saved.append((owner, attr, getattr(owner, attr)))
                    setattr(owner, attr, login_values[attr])

    def restore():
        for owner, attr, value in saved:
            setattr(owner, attr, value)
    return restore
