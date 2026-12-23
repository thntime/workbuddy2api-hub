# -*- coding: utf-8 -*-
"""Phanthy 假上游：只监听 127.0.0.1，真正验证 v1 与 12 段推理签名。"""

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import wb_phanthy_crypto as pc


def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _sha(text):
    if isinstance(text, str):
        text = text.encode("utf-8")
    return _b64(hashlib.sha256(text).digest())


def _verify(pub_b64, canonical, sig_b64):
    try:
        raw = pc.raw_from_spki(pc.b64url_decode(pub_b64))
        return pc.verify(raw, canonical.encode("utf-8"), pc.b64url_decode(sig_b64))
    except Exception:
        return False


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n)

    def _record(self, body=b""):
        st = self.server.state
        st["requests"].append({"method": self.command, "path": self.path,
                               "headers": dict(self.headers), "body": body})

    def _bad(self, msg, status=400, code=""):
        return self._send({"error": {"message": msg, "code": code}}, status)

    def _v1_ok(self, path, body, idempotency, public=None):
        h = self.headers
        canonical = "\n".join([
            "v1", self.command.upper(), path, h.get("x-desktop-timestamp", ""),
            h.get("x-desktop-nonce", ""), _sha(body), idempotency,
        ])
        keys = self.server.state.get("keys") or {}
        pub = public or keys.get("identity")
        return bool(pub) and _verify(pub, canonical, h.get("x-desktop-signature", ""))

    def do_GET(self):
        path, _, query = self.path.partition("?")
        self._record()
        st = self.server.state
        if path == "/api/oauth/profile":
            token = (self.headers.get("Authorization") or "")[7:]
            if not token.startswith("access-"):
                return self._bad("invalid access token", 401)
            return self._send({"account": {"uuid": st["uuid"], "email": "fake@example.com",
                                           "name": "Phanthy Tester"}})
        if path == "/api/work/rewards":
            if not (self.headers.get("Authorization") or "").startswith("Bearer access-"):
                return self._bad("invalid access token", 401)
            return self._send({"wallet": {"availablePoints": st.get("points", 42.5),
                                          "totalPoints": st.get("points", 42.5)}})
        if path == "/api/oauth/rewards":
            if not (self.headers.get("Authorization") or "").startswith("Bearer access-"):
                return self._bad("invalid access token", 401)
            return self._send({"daily": {"server_date": st.get("server_date", "2026-12-23"),
                                          "claimed": bool(st.get("claimed")),
                                          "points": 100}})
        if path == "/api/phanthy_code/models":
            if not (self.headers.get("Authorization") or "").startswith("Bearer access-"):
                return self._bad("invalid access token", 401)
            return self._send(st.get("catalog") or {"schema_version": 0, "models": []})
        return self._bad("unknown path", 404)

    def do_POST(self):
        path, _, query = self.path.partition("?")
        raw = self._body()
        self._record(raw)
        st = self.server.state
        if path == "/oauth/token":
            form = parse_qs(raw.decode("utf-8"))
            grant = (form.get("grant_type") or [""])[0]
            if grant == "authorization_code":
                if (form.get("code") or [""])[0] != st.get("oauth_code", "good-code"):
                    return self._send({"error": "invalid_grant", "error_description": "bad code"}, 400)
                st["oauth_exchanges"] = st.get("oauth_exchanges", 0) + 1
            elif grant == "refresh_token":
                if (form.get("refresh_token") or [""])[0] != st.get("refresh_token", "refresh-1"):
                    return self._send({"error": "invalid_grant", "error_description": "bad refresh"}, 400)
                st["refresh_calls"] = st.get("refresh_calls", 0) + 1
            else:
                return self._send({"error": "invalid_grant"}, 400)
            st["access_n"] = st.get("access_n", 0) + 1
            claims = base64.urlsafe_b64encode(json.dumps({
                "sub": st.get("jwt_sub", "phanthy-sub-1"),
                "exp": int(time.time()) + 1800,
            }, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
            access = "access-%d.%s.sig" % (st["access_n"], claims)
            # 不轮换 refresh：测试客户端必须保留旧值。
            payload = {"access_token": access, "expires_in": 1800,
                       "token_type": "Bearer"}
            if grant == "authorization_code":
                payload["refresh_token"] = st.get("refresh_token", "refresh-1")
            return self._send(payload)
        if path == "/api/oauth/desktop-installations/register":
            try:
                doc = json.loads(raw.decode("utf-8"))
            except Exception:
                return self._bad("bad json")
            if not self._v1_ok(path, raw, self.headers.get("idempotency-key", ""),
                               doc.get("public_key")):
                return self._bad("bad v1 signature", 403)
            if len({doc.get("public_key"), doc.get("device_public_key"),
                    doc.get("inference_public_key")}) != 3:
                return self._bad("keys must be distinct")
            scope = st["uuid"]
            inst = "di_" + _sha(pc.raw_from_spki(pc.b64url_decode(doc["public_key"])))
            dev_can = "\n".join(["desktop-device-v1", scope, inst, doc["public_key"],
                                 doc["inference_public_key"],
                                 self.headers.get("x-desktop-timestamp", ""), ""])
            # device canonical 的 nonce 来自注册请求头，不是 body
            dev_can = dev_can.rsplit("\n", 1)[0] + "\n" + self.headers.get("x-desktop-nonce", "")
            if not _verify(doc["device_public_key"], dev_can, doc["device_signature"]):
                return self._bad("bad device signature", 403)
            if st.get("register_conflict"):
                return self._bad("desktop_installation_conflict", 409,
                                 "desktop_installation_conflict")
            st["keys"] = {"identity": doc["public_key"], "device": doc["device_public_key"],
                          "inference": doc["inference_public_key"]}
            st["registered"] = st.get("registered", 0) + 1
            return self._send({"ok": True})
        if path == "/api/oauth/activities/summary":
            if not self._v1_ok(path, raw, ""):
                return self._bad("bad v1 signature", 403)
            doc = json.loads(raw.decode("utf-8") or "{}")
            keys = st.get("keys") or {}
            if doc.get("inference_public_key") != keys.get("inference"):
                return self._bad("inference key mismatch", 400)
            st["summary_calls"] = st.get("summary_calls", 0) + 1
            st["inference_token"] = "inference-%d" % st["summary_calls"]
            return self._send({"desktop_inference_token": st["inference_token"]})
        if path == "/api/phanthy_code/task_quality":
            if not (self.headers.get("Authorization") or "").startswith("Bearer access-"):
                return self._bad("invalid access token", 401)
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                return self._bad("bad json")
            if body.get("schemaVersion") != 1 or body.get("product") != "phanthy_work":
                return self._bad("bad task_quality schema", 400)
            material = json.dumps(["task-quality", st.get("jwt_sub", "phanthy-sub-1")],
                                  ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if body.get("ownerKey") != hashlib.sha256(material).hexdigest():
                return self._bad("bad ownerKey", 409)
            st["task_quality_calls"] = st.get("task_quality_calls", 0) + 1
            if st.get("bad_task_quality"):
                return self._send({"schemaVersion": 0, "acknowledged": []})
            return self._send({"schemaVersion": 1, "acknowledged": []})
        if path == "/v1/messages":
            keys = st.get("keys") or {}
            if not keys or not st.get("inference_token"):
                return self._bad("device not registered", 401)
            token = self.headers.get("x-phanthy-desktop-session", "")
            if token != st["inference_token"]:
                return self._bad("stale inference token", 403, "request_not_authorized")
            h = self.headers
            canonical = "\n".join([
                "desktop-inference-v2", "POST", path, h.get("x-phanthy-proof-timestamp", ""),
                h.get("x-phanthy-proof-nonce", ""), _sha(raw), _sha(h.get("Authorization", "")),
                _sha(token), h.get("x-request-id", ""),
                h.get("x-claude-code-session-id", ""),
                h.get("x-phanthy-expert-id", ""), h.get("x-phanthy-skill-names", ""),
            ])
            if not _verify(keys["inference"], canonical,
                           h.get("x-phanthy-proof-signature", "")):
                return self._bad("bad inference proof", 403, "request_not_authorized")
            if st.get("force_chat_status_once"):
                code = int(st.pop("force_chat_status_once"))
                return self._bad("forced upstream status %d" % code, code,
                                 {401: "session_expired", 402: "quota_exhausted",
                                  403: "plan_required", 429: "rate_limited"}.get(
                                      code, "upstream_error"))
            if st.get("force_403_once"):
                st["force_403_once"] = False
                return self._bad("inference token expired", 403, "request_not_authorized")
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                return self._bad("bad json")
            if st.get("force_chat_400_once"):
                st["force_chat_400_once"] = False
                return self._bad("bad request", 400, "invalid_request")
            if st.get("force_chat_404_once"):
                st["force_chat_404_once"] = False
                return self._bad("model not found", 404, "model_not_found")
            if body.get("model") == "bad-model":
                return self._bad("model bad-model not found", 404, "model_not_found")
            if body.get("model") == "bad-request-model":
                return self._bad("bad request", 400, "invalid_request")
            st["chat_calls"] = st.get("chat_calls", 0) + 1
            st["last_chat"] = body
            cache_read = int(st.get("cache_read") or 0)
            cache_write = int(st.get("cache_write") or 0)
            start_usage = {"input_tokens": 3}
            if cache_read or cache_write:
                start_usage.update({"cache_read_input_tokens": 0,
                                    "cache_creation_input_tokens": 0})
            events = [("message_start", {"type": "message_start", "message": {
                "id": "msg_fake", "usage": start_usage}})]
            mode = st.get("chat_mode", "text")
            if mode == "thinking":
                events += [
                    ("content_block_start", {"type": "content_block_start", "index": 0,
                     "content_block": {"type": "thinking", "thinking": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "thinking_delta", "thinking": "思考一下"}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    ("content_block_start", {"type": "content_block_start", "index": 1,
                     "content_block": {"type": "text", "text": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 1,
                     "delta": {"type": "text_delta", "text": "OK"}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 1}),
                    ("message_delta", {"type": "message_delta",
                     "delta": {"stop_reason": "end_turn"},
                     "usage": {"output_tokens": 3}}),
                ]
            elif mode == "tool":
                events += [
                    ("content_block_start", {"type": "content_block_start", "index": 0,
                     "content_block": {"type": "tool_use", "id": "toolu_1",
                                       "name": "get_time", "input": {}}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "input_json_delta",
                               "partial_json": "{\"city\":\"Paris\"}"}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    ("message_delta", {"type": "message_delta",
                     "delta": {"stop_reason": "tool_use"},
                     "usage": {"output_tokens": 2}}),
                ]
            else:
                events += [
                    ("content_block_start", {"type": "content_block_start", "index": 0,
                     "content_block": {"type": "text", "text": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "text_delta", "text": "OK"}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    ("message_delta", {"type": "message_delta",
                     "delta": {"stop_reason": "end_turn"},
                     "usage": {"output_tokens": 1}}),
                ]
            events.append(("message_stop", {"type": "message_stop"}))
            if cache_read or cache_write:
                for i, (name, data) in enumerate(events):
                    if name != "message_delta":
                        continue
                    data["usage"].update({
                        "input_tokens": 100,
                        "cache_read_input_tokens": cache_read,
                        "cache_creation_input_tokens": cache_write,
                        "billing_usage": {"openai_usage": {
                            "prompt_tokens": 100 + cache_read + cache_write,
                            "prompt_tokens_details": {"cached_tokens": cache_read},
                        }},
                    })
            out = "".join("event: %s\ndata: %s\n\n" % (name, json.dumps(data))
                          for name, data in events).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if path == "/api/oauth/activities/daily-login/claim":
            key = self.headers.get("idempotency-key", "")
            if not self._v1_ok(path, raw, key):
                return self._bad("bad claim signature", 403)
            if st.get("force_claim_409"):
                return self._bad("already claimed", 409)
            if st.get("claimed"):
                return self._bad("already claimed", 409)
            if st.get("keys"):
                inst = "di_" + _sha(pc.raw_from_spki(pc.b64url_decode(
                    st["keys"]["identity"])))
                expected = "daily:%s:%s" % (inst, st.get("server_date", "2026-12-23"))
                if key != expected:
                    return self._bad("bad idempotency key", 400)
            st["claimed"] = True
            st["claimed_at"] = st.get("claimed_at", 0) + 1
            return self._send({"granted": True, "points": 100})
        return self._bad("unknown path", 404)


def start_server(seed=None):
    state = {
        "requests": [], "uuid": "phanthy-account-1", "oauth_code": "good-code",
        "refresh_token": "refresh-1", "server_date": "2026-12-23",
        "points": 42.5, "claimed": False,
        "catalog": {
            "schema_version": 1, "default_model": "Phanthy-fast",
            "models": [{
                "id": "Phanthy-fast", "label": "Phanthy Fast Dynamic",
                "context_window": 123456,
                "limits": {"max_output_tokens": 16000},
                "capabilities": {"reasoning_efforts": ["none", "low", "high", "max"]},
                "pricing": {"input_credits_per_million_tokens": 3000},
            }],
        },
    }
    if seed:
        state.update(seed)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.state = state
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv


def stop_server(srv):
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass


def patch_phanthy_module(mod, base):
    old = (mod.BASE, mod.CALLBACK)
    mod.BASE = base
    mod.CALLBACK = base + "/oauth/code/success"
    def restore():
        mod.BASE, mod.CALLBACK = old
    return restore
