# -*- coding: utf-8 -*-
"""Phanthy 第六出口：真实 wb_proxy + 假上游的端到端路由测试。"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-phanthy-routing-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]

import wb_proxy  # noqa: E402
import wb_phanthy as P  # noqa: E402
import wb_settings  # noqa: E402
from _fake_phanthy import patch_phanthy_module, start_server, stop_server  # noqa: E402

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] " + label)
    else:
        FAIL += 1
        print("  [FAIL] " + label + ("  " + str(extra)[:400] if extra else ""))


def call_raw(method, path, body=None, headers=None):
    hdrs = dict(headers or {})
    if isinstance(body, dict):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        data = body
    else:
        data = None
    req = urllib.request.Request(HUB + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), dict(exc.headers)


def call_json(method, path, payload=None, key=None, token=None):
    hdrs = {}
    if key:
        hdrs["Authorization"] = "Bearer " + key
    if token:
        hdrs["X-Panel-Token"] = token
    st, raw, _ = call_raw(method, path, payload, hdrs)
    try:
        return st, json.loads(raw) if raw else {}
    except Exception:
        return st, {"_raw": raw}


def sse_objects(raw):
    out = []
    for line in raw.splitlines():
        if line.startswith("data: "):
            data = line[6:].strip()
            if data and data != "[DONE]":
                try:
                    out.append(json.loads(data))
                except Exception:
                    pass
    return out


class FakePool(object):
    accounts = ()

    def get(self, uid):
        return None

    def __getattr__(self, name):
        raise AssertionError("WorkBuddy pool used: %s" % name)


srv = start_server()
restore = patch_phanthy_module(P, "http://127.0.0.1:%d" % srv.server_port)
hub = wb_proxy.GatewayServer(("127.0.0.1", 0), wb_proxy.Handler)
threading.Thread(target=hub.serve_forever, daemon=True).start()
HUB = "http://127.0.0.1:%d" % hub.server_address[1]
KEY = "hub-ph-key-1234"
OPEN_KEY = "hub-ph-open-1234"

try:
    wb_proxy.POOL = FakePool()
    wb_proxy.CURRENT_REALM = "intl"
    wb_proxy.API_KEY = None
    wb_settings.set_enable_anthropic_messages(ACCOUNTS, True)
    wb_settings.set_api_keys(ACCOUNTS, [
        {"key": KEY, "name": "ph-test", "realm": "phanthy"},
        {"key": OPEN_KEY, "name": "ph-open", "realm": ""},
    ])
    P.save_config(ACCOUNTS, {"enabled": False})
    P.invalidate_pool(ACCOUNTS)
    st_login, login_body = call_json("POST", "/panel/login", {"password": "admin"})
    PANEL = login_body.get("token", "")
    check("panel login", st_login == 200 and PANEL, (st_login, login_body))

    print("== 默认关闭隔离 ==")
    st, info = call_json("GET", "/realm", token=PANEL)
    check("disabled: /realm omits phanthy",
          st == 200 and "phanthy" not in (info.get("options") or []), info)
    st, rejected = call_json("POST", "/realm", {"realm": "phanthy"}, token=PANEL)
    check("disabled: switch rejected", st == 400, (st, rejected))
    st, mo = call_json("GET", "/v1/models?realm=phanthy", key=KEY)
    check("disabled: models blocked", st in (400, 403, 503) or not mo.get("data"),
          (st, mo))

    print("== 设置、OAuth、概览 ==")
    st, saved = call_json("POST", "/settings/save",
                          {"phanthy": {"enabled": True}}, token=PANEL)
    check("settings save enables phanthy",
          st == 200 and (saved.get("phanthy") or {}).get("enabled") is True,
          (st, saved))
    st, info = call_json("GET", "/realm", token=PANEL)
    check("enabled: /realm lists phanthy",
          st == 200 and "phanthy" in (info.get("options") or []), info)
    st, start = call_json("POST", "/phanthy/oauth/start", {}, token=PANEL)
    check("oauth start returns authorize url + login_id",
          st == 200 and "/oauth/authorize?" in start.get("url", "")
          and start.get("login_id"), (st, start))
    check("oauth url is PKCE S256 + phanthy-code-cli",
          "code_challenge_method=S256" in start.get("url", "")
          and "client_id=phanthy-code-cli" in start.get("url", ""), start.get("url"))
    st, done = call_json("POST", "/phanthy/oauth/complete", {
        "login_id": start.get("login_id"),
        "callback": "https://code.phanthy.com/oauth/code/success?code=good-code&state="
                    + start.get("state", ""),
    }, token=PANEL)
    check("oauth complete creates one account", st == 200 and done.get("ok"), (st, done))
    st, ov = call_json("GET", "/phanthy/overview", token=PANEL)
    rows = ov.get("accounts") or []
    check("overview lists account and never leaks tokens",
          st == 200 and len(rows) == 1 and rows[0].get("uid") == "phanthy-account-1"
          and "access_token" not in json.dumps(ov), (st, ov))
    st, bad = call_json("POST", "/phanthy/oauth/complete", {
        "login_id": "bad", "callback": "https://x/?code=x&state=y"}, token=PANEL)
    check("invalid OAuth state rejected", st == 400, (st, bad))
    st, refreshed = call_json("POST", "/phanthy/models/refresh", {}, token=PANEL)
    check("models refresh reads schema_version=1 account catalog",
          st == 200 and refreshed.get("ok") is True
          and refreshed.get("source") == "remote"
          and refreshed.get("count") == 1, (st, refreshed))

    print("== 模型与三类入口 ==")
    st, mlist = call_json("GET", "/v1/models?realm=phanthy", key=KEY)
    ids = {m["id"] for m in (mlist.get("data") or [])}
    fast = next((m for m in (mlist.get("data") or [])
                 if m.get("id") == "Phanthy-fast"), {})
    check("phanthy models return remote catalog and realm",
          st == 200 and mlist.get("realm") == "phanthy" and "Phanthy-fast" in ids
          and fast.get("context_window") == 123456
          and fast.get("max_tokens") == 16000
          and "off" in (fast.get("reasoning_efforts") or [])
          and (mlist.get("catalog") or {}).get("source") == "remote",
          (st, sorted(ids)))
    st, mall = call_json("GET", "/v1/models?realm=all", key=KEY)
    check("realm=all includes phanthy", "Phanthy-fast" in {
        m["id"] for m in (mall.get("data") or [])}, st)

    st, raw_s, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    }, {"Authorization": "Bearer " + KEY})
    evs = sse_objects(raw_s)
    text = "".join(e["choices"][0]["delta"].get("content") or "" for e in evs
                   if e.get("choices") and e["choices"][0].get("delta"))
    usage = [e for e in evs if e.get("usage")]
    check("chat stream returns real text and usage",
          st == 200 and text == "OK" and usage
          and usage[0]["usage"].get("prompt_tokens") == 3
          and usage[0]["usage"].get("completion_tokens") == 1,
          (st, text, usage[:1], raw_s[:100]))
    srv.state["cache_read"] = 8000
    srv.state["cache_write"] = 1000
    st, raw_cache, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    }, {"Authorization": "Bearer " + KEY})
    cache_usage = [e for e in sse_objects(raw_cache) if e.get("usage")]
    srv.state.pop("cache_read", None)
    srv.state.pop("cache_write", None)
    check("chat stream preserves Anthropic cache read/write usage",
          st == 200 and cache_usage
          and cache_usage[0]["usage"].get("prompt_tokens") == 9100
          and cache_usage[0]["usage"].get("cached_tokens") == 8000
          and cache_usage[0]["usage"].get("prompt_cache_write_tokens") == 1000
          and cache_usage[0]["usage"].get("total_tokens") == 9101,
          (st, cache_usage[:1], raw_cache[:200]))
    st, ns = call_json("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": False,
        "messages": [{"role": "user", "content": "hi"}],
    }, key=KEY)
    content = (((ns.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    check("chat nonstream returns OK", st == 200 and content == "OK", (st, ns))
    st, uba = call_json("GET", "/usage/by-account", token=PANEL)
    row = next((r for r in (uba.get("accounts") or [])
                if str(r.get("account")) == "phanthy-account-1"), None)
    check("phanthy usage lands in the existing per-account ledger",
          st == 200 and row is not None and int(row.get("requests") or 0) >= 1
          and int(row.get("total_tokens") or 0) > 0, (st, uba))

    srv.state["chat_mode"] = "thinking"
    st, raw_think, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": True,
        "messages": [{"role": "user", "content": "think"}],
    }, {"Authorization": "Bearer " + KEY})
    tevs = sse_objects(raw_think)
    thinking = "".join(e["choices"][0]["delta"].get("reasoning_content") or ""
                       for e in tevs if e.get("choices") and e["choices"][0].get("delta"))
    check("thinking_delta is preserved as reasoning_content",
          st == 200 and "思考一下" in thinking, (st, thinking))
    srv.state["chat_mode"] = "tool"
    st, raw_tool, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": True,
        "messages": [{"role": "user", "content": "what time"}],
        "tools": [{"type": "function", "function": {
            "name": "get_time", "parameters": {"type": "object", "properties": {}}}}],
    }, {"Authorization": "Bearer " + KEY})
    tool_evs = sse_objects(raw_tool)
    tool_names = [c.get("function", {}).get("name") for e in tool_evs
                  for c in (e.get("choices") or [{}])[0].get("delta", {}).get("tool_calls", [])
                  if isinstance(c, dict)]
    finishes = [e["choices"][0].get("finish_reason") for e in tool_evs
                if e.get("choices") and e["choices"][0].get("finish_reason")]
    check("tool_use input_json_delta is preserved as tool_calls + finish_reason",
          st == 200 and "get_time" in tool_names and "tool_calls" in finishes,
          (st, tool_names, finishes))
    srv.state["chat_mode"] = "text"

    st, rr, _ = call_raw("POST", "/v1/responses", {
        "model": "Phanthy-fast", "input": "hello", "stream": False,
    }, {"Authorization": "Bearer " + KEY})
    check("/v1/responses works", st == 200 and "OK" in rr, (st, rr[:200]))
    st, mm, _ = call_raw("POST", "/v1/messages", {
        "model": "Phanthy-fast", "max_tokens": 64,
        "messages": [{"role": "user", "content": "hello"}],
    }, {"Authorization": "Bearer " + KEY, "anthropic-version": "2023-06-01"})
    check("/v1/messages works", st == 200 and "OK" in mm, (st, mm[:200]))
    before_400 = srv.state.get("chat_calls", 0)
    srv.state["force_chat_400_once"] = True
    st, bad400 = call_json("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": False,
        "messages": [{"role": "user", "content": "bad"}],
    }, key=KEY)
    check("400 is returned without switching/repeating on another account",
          st == 400 and srv.state.get("chat_calls") == before_400, (st, bad400))
    before_404 = srv.state.get("chat_calls", 0)
    srv.state["force_chat_404_once"] = True
    st, bad404 = call_json("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": False,
        "messages": [{"role": "user", "content": "bad"}],
    }, key=KEY)
    check("404 is returned without switching/repeating on another account",
          st == 404 and srv.state.get("chat_calls") == before_404, (st, bad404))

    print("== 积分 / 签到 ==")
    st, cr = call_json("POST", "/phanthy/credits/refresh", {}, token=PANEL)
    check("credit refresh reads wallet.availablePoints",
          st == 200 and cr.get("results", [{}])[0].get("credits") == 42.5, (st, cr))
    st, ov2 = call_json("GET", "/phanthy/overview", token=PANEL)
    check("overview balance equals wallet", (ov2.get("accounts") or [{}])[0].get("credits")
          == 42.5, ov2)
    st, ck = call_json("POST", "/phanthy/accounts/checkin",
                       {"uids": ["phanthy-account-1"]}, token=PANEL)
    check("manual checkin returns claimed",
          st == 200 and (ck.get("results") or [{}])[0].get("status") == "claimed",
          (st, ck))
    st, ck2 = call_json("POST", "/phanthy/accounts/checkin",
                        {"uids": ["phanthy-account-1"]}, token=PANEL)
    check("repeated checkin does not claim twice",
          st == 200 and (ck2.get("results") or [{}])[0].get("status") == "done",
          (st, ck2))

    print("== realm 选择 ==")
    st, raw_x, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "Phanthy-fast", "stream": False,
        "messages": [{"role": "user", "content": "x"}],
    }, {"Authorization": "Bearer " + OPEN_KEY, "X-Realm": "phanthy",
        "Content-Type": "application/json"})
    check("X-Realm selects phanthy", st == 200 and "OK" in raw_x, (st, raw_x[:150]))
    st, raw_q, _ = call_raw("POST", "/v1/chat/completions?realm=phanthy", {
        "model": "Phanthy-fast", "stream": False,
        "messages": [{"role": "user", "content": "q"}],
    }, {"Authorization": "Bearer " + OPEN_KEY, "Content-Type": "application/json"})
    check("?realm=phanthy selects phanthy", st == 200 and "OK" in raw_q, (st, raw_q[:150]))
finally:
    try:
        wb_proxy.CURRENT_REALM = "intl"
        wb_settings.save(ACCOUNTS, wb_settings.load(ACCOUNTS))
        P.invalidate_pool(ACCOUNTS)
    except Exception:
        pass
    hub.shutdown()
    hub.server_close()
    restore()
    stop_server(srv)

print("\nRESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
