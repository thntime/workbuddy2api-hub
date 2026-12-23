# -*- coding: utf-8 -*-
"""QuWork 第五出口：真实 wb_proxy handler + 假上游的端到端路由测试。"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-quwork-routing-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]
USAGE = os.environ["WB_PROXY_USAGE_DIR"]

import wb_proxy  # noqa: E402
import wb_quwork as Q  # noqa: E402
import wb_settings  # noqa: E402
from _fake_quwork import patch_quwork_module, start_server, stop_server  # noqa: E402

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
        with urllib.request.urlopen(req, timeout=30) as resp:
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
        if not line.startswith("data: "):
            continue
        data = line[6:].strip()
        if not data or data == "[DONE]":
            continue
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


srv, state, base = start_server()
restore_quwork = patch_quwork_module(Q, base)

hub = wb_proxy.GatewayServer(("127.0.0.1", 0), wb_proxy.Handler)
threading.Thread(target=hub.serve_forever, daemon=True).start()
HUB = "http://127.0.0.1:%d" % hub.server_address[1]

KEY = "hub-qw-key-1234"
OPEN_KEY = "hub-qw-open-1234"

try:
    wb_proxy.POOL = FakePool()
    wb_proxy.CURRENT_REALM = "intl"
    wb_proxy.API_KEY = None
    wb_settings.set_enable_anthropic_messages(ACCOUNTS, True)
    wb_settings.set_api_keys(ACCOUNTS, [
        {"key": KEY, "name": "qw-test", "realm": "quwork"},
        {"key": OPEN_KEY, "name": "qw-open", "realm": ""},
    ])
    Q.save_config(ACCOUNTS, {"enabled": False})
    Q.invalidate_pool(ACCOUNTS)

    st_login, login_body = call_json("POST", "/panel/login", {"password": "admin"})
    check("panel login", st_login == 200 and login_body.get("token"), (st_login, login_body))
    PANEL_TOK = login_body.get("token", "")

    print("== default-off isolation ==")
    st, realm_info = call_json("GET", "/realm", token=PANEL_TOK)
    check("disabled: /realm omits quwork",
          st == 200 and "quwork" not in (realm_info.get("options") or []), realm_info)
    st, rej = call_json("POST", "/realm", {"realm": "quwork"}, token=PANEL_TOK)
    check("disabled: switch to quwork rejected", st == 400, (st, rej))
    st, mod_off = call_json("GET", "/v1/models?realm=quwork", key=KEY)
    check("disabled: /v1/models?realm=quwork blocked",
          st in (400, 403, 503) or not (mod_off.get("data") or []), (st, mod_off))

    print("== enable, import, admin ==")
    st, saved = call_json("POST", "/settings/save", {
        "quwork": {"enabled": True, "credits_auto_claim": True},
    }, token=PANEL_TOK)
    check("settings save enables quwork",
          st == 200 and (saved.get("quwork") or {}).get("enabled") is True, (st, saved))
    st, realm_on = call_json("GET", "/realm", token=PANEL_TOK)
    check("enabled: /realm lists quwork",
          st == 200 and "quwork" in (realm_on.get("options") or []), realm_on)

    state["uid"] = 123
    payload = {"version": 2, "session": {
        "accessToken": "access-a", "llmToken": "sk-fake-quwork",
        "expiresAt": 4102444800000, "user": {"id": 123, "username": "tester"}}}
    st, imp = call_json("POST", "/quwork/accounts/import", {
        "input": json.dumps(payload)}, token=PANEL_TOK)
    check("/quwork/accounts/import ok", st == 200 and imp.get("ok"), (st, imp))
    st, ov = call_json("GET", "/quwork/overview", token=PANEL_TOK)
    check("GET /quwork/overview lists account",
          st == 200 and len(ov.get("accounts") or []) == 1, (st, ov))
    st, acct_imp = call_json("POST", "/quwork/accounts/import", {
        "input": json.dumps(payload)}, token=PANEL_TOK)
    check("duplicate import does not create a second account",
          st == 200 and len((Q.pool_for(ACCOUNTS, trigger_auto=False)).accounts) == 1,
          (st, acct_imp))

    print("== probe / checkin activity / proxy-slot ==")
    st, pr = call_json("POST", "/quwork/accounts/probe", {"uid": "123"},
                       token=PANEL_TOK)
    pr_row = (pr.get("results") or [{}])[0]
    check("POST /quwork/accounts/probe returns {ok,total,results} and is read-only",
          st == 200 and pr.get("ok") is True and pr.get("total") == 1
          and pr_row.get("uid") == "123"
          and pr_row.get("status") == "claimable"
          and pr_row.get("ok") is False
          and state.get("claim_calls", 0) == 0,
          (st, pr, state.get("claim_calls")))
    check("probe result has the checkin result fields",
          all(k in pr_row for k in ("uid", "ok", "status", "message", "checked_at",
                                    "consecutive_days", "next_refresh_at",
                                    "next_checkin_at")), pr_row)
    check("probe leaves checked_in/checkin state untouched",
          "checked_in" not in (Q.pool_for(ACCOUNTS, trigger_auto=False).get("123").auth)
          and Q.pool_for(ACCOUNTS, trigger_auto=False).get("123").checkin is None,
          Q.pool_for(ACCOUNTS, trigger_auto=False).get("123").auth)
    st, phist = call_json("GET", "/activity/history?range=7d&task=checkin&uid=123",
                          token=PANEL_TOK)
    prows = phist.get("rows") or []
    check("probe writes a manual quwork activity row readable via /activity/history",
          st == 200 and any(r.get("realm") == "quwork" and r.get("uid") == "123"
                            and r.get("task") == "checkin"
                            and r.get("trigger") == "manual"
                            and r.get("ok") is False
                            and "探测" in (r.get("message") or "")
                            for r in prows), (st, phist))
    state["can_claim"] = True
    state["claimed"] = False
    st, ck = call_json("POST", "/quwork/accounts/checkin", {"uids": ["123"]},
                       token=PANEL_TOK)
    check("checkin by uids keeps {ok,checked,total,results}",
          st == 200 and ck.get("ok") is True and ck.get("checked") == 1
          and ck.get("total") == 1 and len(ck.get("results") or []) == 1,
          (st, ck))
    st, hist = call_json("GET", "/activity/history?range=7d&task=checkin&uid=123",
                         token=PANEL_TOK)
    hrows = hist.get("rows") or []
    check("manual checkin writes quwork activity readable via /activity/history",
          st == 200 and any(r.get("realm") == "quwork" and r.get("uid") == "123"
                            and r.get("task") == "checkin"
                            and r.get("trigger") == "manual"
                            and r.get("ok") is True
                            and "签到成功" in (r.get("message") or "")
                            for r in hrows), (st, hist))
    check("activity history never exposes credential fields",
          all("access_token" not in r and "llm_token" not in r
              and "proxy" not in r for r in hrows), hrows[:1])
    st, bad_slot = call_json("POST", "/quwork/accounts/proxy-slot", {
        "uid": "123", "slot_id": "slot-nope"}, token=PANEL_TOK)
    check("unknown proxy slot is rejected with 400", st == 400, (st, bad_slot))
    # 路由测试的 FakePool 刻意不带 WorkBuddy 池（/proxy/slots/save 会用到它），
    # 所以这里直接用 wb_settings 配置一个槽；QuWork 的校验读的就是这份配置。
    wb_settings.set_proxy_slots(ACCOUNTS, [
        {"id": "slot-1", "url": "socks5://127.0.0.1:9", "name": "route-test"}])
    Q.invalidate_pool(ACCOUNTS)
    st, bound = call_json("POST", "/quwork/accounts/proxy-slot", {
        "uid": "123", "slot_id": "slot-1"}, token=PANEL_TOK)
    check("bind proxy-slot returns {ok,uid,proxy_slot}",
          st == 200 and bound.get("ok") is True and bound.get("uid") == "123"
          and bound.get("proxy_slot") == "slot-1", (st, bound))
    st, ov2 = call_json("GET", "/quwork/overview", token=PANEL_TOK)
    ov_acct = (ov2.get("accounts") or [{}])[0]
    check("overview account exposes proxy_slot + proxy",
          st == 200 and ov_acct.get("proxy_slot") == "slot-1"
          and ov_acct.get("proxy") == "socks5://127.0.0.1:9", ov_acct)
    st, unbound = call_json("POST", "/quwork/accounts/proxy-slot", {
        "uid": "123", "slot_id": ""}, token=PANEL_TOK)
    check("empty slot_id unbinds and clears runtime proxy",
          st == 200 and unbound.get("ok") is True
          and unbound.get("proxy_slot") == "" and unbound.get("proxy") == "",
          (st, unbound))
    wb_settings.set_proxy_slots(ACCOUNTS, [])
    Q.invalidate_pool(ACCOUNTS)
    st, ov3 = call_json("GET", "/quwork/overview", token=PANEL_TOK)
    check("unbound account stays direct after slots are cleared",
          st == 200 and (ov3.get("accounts") or [{}])[0].get("proxy_slot") == ""
          and (ov3.get("accounts") or [{}])[0].get("proxy") == "",
          (st, ov3))
    st, ka = call_json("POST", "/quwork/keepalive", {"uids": ["123"]},
                       token=PANEL_TOK)
    check("keepalive accepts uids and still returns {ok,refreshed:int}",
          st == 200 and ka.get("ok") is True
          and isinstance(ka.get("refreshed"), int), (st, ka))
    st, rc = call_json("POST", "/quwork/accounts/reserve-credits", {
        "uid": "123", "reserve_credits": 100.5}, token=PANEL_TOK)
    check("reserve-credits stores the threshold and reports it",
          st == 200 and rc.get("ok") is True
          and rc.get("reserve_credits") == 100.5, (st, rc))
    st, ov_rc = call_json("GET", "/quwork/overview", token=PANEL_TOK)
    ov_rc_acct = (ov_rc.get("accounts") or [{}])[0]
    check("overview exposes reserve_credits + reserve_hit",
          st == 200 and ov_rc_acct.get("reserve_credits") == 100.5
          and ov_rc_acct.get("reserve_hit") is True, ov_rc_acct)
    check("overview.stats.healthy excludes the reserve-hit account",
          (ov_rc.get("stats") or {}).get("healthy") == 0
          and (ov_rc.get("stats") or {}).get("reserved") == 1,
          ov_rc.get("stats"))
    st, bad_rc = call_json("POST", "/quwork/accounts/reserve-credits", {
        "uid": "123", "reserve_credits": -1}, token=PANEL_TOK)
    check("negative reserve-credits is rejected with 400", st == 400,
          (st, bad_rc))
    st, missing_rc = call_json("POST", "/quwork/accounts/reserve-credits", {
        "reserve_credits": 10}, token=PANEL_TOK)
    check("reserve-credits without uid is rejected with 400", st == 400,
          (st, missing_rc))
    st, unknown_rc = call_json("POST", "/quwork/accounts/reserve-credits", {
        "uid": "no-such-uid", "reserve_credits": 10}, token=PANEL_TOK)
    check("reserve-credits for an unknown uid is rejected with 404", st == 404,
          (st, unknown_rc))
    st, cleared_rc = call_json("POST", "/quwork/accounts/reserve-credits", {
        "uid": "123", "reserve_credits": ""}, token=PANEL_TOK)
    check("empty reserve_credits clears the threshold",
          st == 200 and cleared_rc.get("reserve_credits") is None, (st, cleared_rc))
    st, ov_rc2 = call_json("GET", "/quwork/overview", token=PANEL_TOK)
    ov_rc2_acct = (ov_rc2.get("accounts") or [{}])[0]
    check("cleared reserve_credits leaves reserve_hit false",
          st == 200 and ov_rc2_acct.get("reserve_credits") is None
          and ov_rc2_acct.get("reserve_hit") is False
          and (ov_rc2.get("stats") or {}).get("healthy") == 1
          and (ov_rc2.get("stats") or {}).get("reserved") == 0, ov_rc2_acct)

    print("== direct login: phone SMS + WeChat QR ==")
    state["sms_code"] = "2468"
    st, unauth_sms = call_json("POST", "/quwork/accounts/login/sms/send",
                               {"phone": "13800000000"})
    check("login endpoints require the panel session", st == 401, (st, unauth_sms))
    st, sms_sent = call_json("POST", "/quwork/accounts/login/sms/send",
                             {"phone": "13800000000"}, token=PANEL_TOK)
    check("POST /quwork/accounts/login/sms/send ok",
          st == 200 and sms_sent.get("ok") and state["sms_calls"] == 1,
          (st, sms_sent))
    st, bad_sms = call_json("POST", "/quwork/accounts/login/sms", {
        "phone": "13800000000", "verification_code": "0000"}, token=PANEL_TOK)
    check("wrong SMS code returns 400 with the upstream message",
          st == 400 and "验证码错误" in json.dumps(bad_sms, ensure_ascii=False),
          (st, bad_sms))
    st, phone_ok = call_json("POST", "/quwork/accounts/login/sms", {
        "phone": "13800000000", "verification_code": "2468"}, token=PANEL_TOK)
    check("phone login succeeds and joins the existing account",
          st == 200 and phone_ok.get("ok") and
          len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts) == 1,
          (st, phone_ok))
    state["wechat_poll_sequence"] = [{"errcode": 405, "code": "wx-code-route"}]
    st, wx_start = call_json("POST", "/quwork/accounts/login/wechat/start", {},
                              token=PANEL_TOK)
    check("wechat start returns session + official QR url",
          st == 200 and wx_start.get("status") == "pending" and
          wx_start.get("session_id") and "wb-fake-wechat-uuid" in
          (wx_start.get("qr_image_url") or ""), (st, wx_start))
    st, wx_poll = call_json("POST", "/quwork/accounts/login/wechat/poll", {
        "session_id": wx_start.get("session_id")}, token=PANEL_TOK)
    check("wechat poll reaches success and stores one account",
          st == 200 and wx_poll.get("status") == "success" and
          len(Q.pool_for(ACCOUNTS, trigger_auto=False).accounts) == 1,
          (st, wx_poll))
    check("wechat tokens are never echoed in poll response",
          "access-login-wechat" not in json.dumps(wx_poll, ensure_ascii=False) and
          "wechat_token" not in json.dumps(wx_poll, ensure_ascii=False), wx_poll)

    print("== models ==")
    st, mlist = call_json("GET", "/v1/models?realm=quwork", key=KEY)
    ids = {m["id"] for m in (mlist.get("data") or [])}
    check("/v1/models?realm=quwork has the 12 plugin models",
          st == 200 and len(ids) == 12 and "deepseek-flash" in ids, (st, sorted(ids)))
    st, mlist_all = call_json("GET", "/v1/models?realm=all", key=KEY)
    ids_all = {m["id"] for m in (mlist_all.get("data") or [])}
    check("realm=all includes quwork", "deepseek-flash" in ids_all, (st, len(ids_all)))

    print("== chat completions (stream & non-stream) ==")
    st, raw_s, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    }, {"Authorization": "Bearer " + KEY})
    evs = sse_objects(raw_s)
    txt = "".join(e["choices"][0]["delta"].get("content") or ""
                  for e in evs if e.get("choices") and e["choices"][0].get("delta"))
    usage_ev = [e for e in evs if e.get("usage")]
    check("chat stream ok", st == 200 and "你好，我是 QuWork。" in txt, (st, txt))
    check("chat stream carries usage", bool(usage_ev) and
          usage_ev[0]["usage"].get("prompt_tokens") == 11, usage_ev[:1])

    st, ns_obj = call_json("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": False,
        "messages": [{"role": "user", "content": "hi"}],
    }, key=KEY)
    content = (((ns_obj.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    check("chat nonstream ok", st == 200 and "你好，我是 QuWork。" in content,
          (st, ns_obj))
    st, uba = call_json("GET", "/usage/by-account", token=PANEL_TOK)
    uba_rows = uba.get("accounts") or []
    qw_usage = next((r for r in uba_rows if str(r.get("account")) == "123"), None)
    check("/usage/by-account maps quwork usage by uid (no overview.usage needed)",
          st == 200 and qw_usage is not None
          and int(qw_usage.get("requests") or 0) >= 1
          and int(qw_usage.get("total_tokens") or 0) > 0, (st, uba_rows[:3]))
    today = uba.get("today") or {}
    check("/usage/by-account today is keyed by the quwork uid",
          isinstance(today.get("123"), dict)
          and int(today["123"].get("total_tokens") or 0) > 0, (st, today))

    print("== reasoning / tool / image ==")
    state["chat_mode"] = "reasoning"
    st, raw_r, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": True,
        "messages": [{"role": "user", "content": "think"}],
    }, {"Authorization": "Bearer " + KEY})
    evs = sse_objects(raw_r)
    reasoning = "".join(e["choices"][0]["delta"].get("reasoning_content") or ""
                        for e in evs if e.get("choices") and e["choices"][0].get("delta"))
    check("reasoning_content is preserved", st == 200 and "思考一下" in reasoning,
          (st, reasoning))

    state["chat_mode"] = "tool"
    st, raw_t, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": True,
        "messages": [{"role": "user", "content": "what time"}],
        "tools": [{"type": "function", "function": {
            "name": "get_time", "parameters": {"type": "object", "properties": {}}}}],
    }, {"Authorization": "Bearer " + KEY})
    evs = sse_objects(raw_t)
    tool_names = [c.get("function", {}).get("name")
                  for e in evs for c in (e.get("choices") or [{}])[0].get("delta", {}).get("tool_calls", [])
                  if isinstance(c, dict)]
    check("tool_calls pass through", st == 200 and "get_time" in tool_names,
          (st, tool_names))

    state["chat_mode"] = "text"
    tiny_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    st, raw_img, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": False,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + tiny_png}},
        ]}],
    }, {"Authorization": "Bearer " + KEY})
    image_seen = "image_url" in json.dumps(state.get("last_chat_body") or {},
                                             ensure_ascii=False)
    check("image input reaches upstream", st == 200 and image_seen, (st, raw_img[:100]))

    print("== responses & messages ==")
    st, resp_raw, _ = call_raw("POST", "/v1/responses", {
        "model": "deepseek-flash", "input": "hello", "stream": False,
    }, {"Authorization": "Bearer " + KEY})
    check("/v1/responses ok", st == 200 and "你好，我是 QuWork。" in resp_raw,
          (st, resp_raw[:200]))
    st, ant_raw, _ = call_raw("POST", "/v1/messages", {
        "model": "deepseek-flash", "max_tokens": 1024,
        "messages": [{"role": "user", "content": "hello"}],
    }, {"Authorization": "Bearer " + KEY, "anthropic-version": "2023-06-01"})
    check("/v1/messages ok", st == 200 and "你好，我是 QuWork。" in ant_raw,
          (st, ant_raw[:200]))

    print("== realm selection paths ==")
    st, xr = call_json("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": False,
        "messages": [{"role": "user", "content": "xrealm"}],
    }, key=OPEN_KEY)
    check("unbound key without X-Realm goes to default intl (no quwork)", st != 200,
          st)
    hdr = {"Authorization": "Bearer " + OPEN_KEY, "X-Realm": "quwork",
           "Content-Type": "application/json"}
    st, raw_x, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": False,
        "messages": [{"role": "user", "content": "xrealm"}],
    }, hdr)
    check("X-Realm selects quwork", st == 200 and "你好，我是 QuWork。" in raw_x,
          (st, raw_x[:120]))
    st, raw_q, _ = call_raw("POST", "/v1/chat/completions?realm=quwork", {
        "model": "deepseek-flash", "stream": False,
        "messages": [{"role": "user", "content": "qrealm"}],
    }, {"Authorization": "Bearer " + OPEN_KEY, "Content-Type": "application/json"})
    check("?realm=quwork selects quwork", st == 200 and "你好，我是 QuWork。" in raw_q,
          (st, raw_q[:120]))
    st, sw = call_json("POST", "/realm", {"realm": "quwork"}, token=PANEL_TOK)
    check("default realm switch accepted", st == 200, (st, sw))
    st, raw_d, _ = call_raw("POST", "/v1/chat/completions", {
        "model": "deepseek-flash", "stream": False,
        "messages": [{"role": "user", "content": "default"}],
    }, {"Authorization": "Bearer " + OPEN_KEY, "Content-Type": "application/json"})
    check("default exit selects quwork", st == 200 and "你好，我是 QuWork。" in raw_d,
          (st, raw_d[:120]))

finally:
    try:
        wb_proxy.CURRENT_REALM = "intl"
        wb_settings.save(ACCOUNTS, wb_settings.load(ACCOUNTS))
        Q.invalidate_pool(ACCOUNTS)
    except Exception:
        pass
    hub.shutdown()
    hub.server_close()
    restore_quwork()
    stop_server(srv)

print("\nRESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
