# -*- coding: utf-8 -*-
"""Phanthy 第六出口：纯标准库 Ed25519、OAuth、三把设备密钥与签名推理。"""
import base64
import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-phanthy-native-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]

import wb_phanthy as P  # noqa: E402
import wb_phanthy_crypto as C  # noqa: E402
from _fake_phanthy import start_server, stop_server, patch_phanthy_module  # noqa: E402

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] " + label)
    else:
        FAIL += 1
        print("  [FAIL] " + label + ("  " + str(extra)[:500] if extra else ""))


def _clear():
    folder = os.path.join(ACCOUNTS, "phanthy")
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    P.invalidate_pool(ACCOUNTS)


def _login(cfg, srv):
    st = P.oauth_start(ACCOUNTS)
    out = P.oauth_complete(cfg, {
        "login_id": st["login_id"],
        "callback": "https://code.phanthy.com/oauth/code/success?code=good-code&state="
                    + st["state"],
    })
    return st, out, P.pool_for(ACCOUNTS, trigger_auto=False).accounts[0]


srv = start_server()
restore = patch_phanthy_module(P, "http://127.0.0.1:%d" % srv.server_port)
try:
    print("== Ed25519 RFC 8032 ==")
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    pub = C.public_key_from_seed(seed)
    sig = C.sign(seed, b"")
    check("RFC 8032 vector 1 public key",
          pub.hex() == "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
          pub.hex())
    check("RFC 8032 vector 1 signature",
          sig.hex() == ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"))
    check("verify true then tamper false",
          C.verify(pub, b"", sig) and not C.verify(pub, b"x", sig))
    check("SPKI and PKCS8 roundtrip",
          C.raw_from_spki(C.spki_from_raw(pub)) == pub
          and C.seed_from_pkcs8(C.pkcs8_from_seed(seed)) == seed)
    inst = C.installation_id_from_public(pub)
    check("installationId is di_ + sha256(raw public)",
          inst == "di_" + C.b64url_encode(hashlib.sha256(pub).digest()), inst)

    print("== OAuth / account ==")
    _clear()
    P.save_config(ACCOUNTS, {"enabled": False})
    cfg = P.load_config(ACCOUNTS)
    st = P.oauth_start(ACCOUNTS)
    params = {k: v[0] for k, v in urllib.parse.parse_qs(
        st["url"].split("?", 1)[1]).items()}
    check("authorize uses phanthy-code-cli + PKCE S256",
          params.get("client_id") == "phanthy-code-cli"
          and params.get("code_challenge_method") == "S256"
          and len(params.get("code_challenge", "")) >= 40, st["url"])
    check("scope includes inference/session",
          "user:inference" in params.get("scope", "")
          and "user:sessions:claude_code" in params.get("scope", ""))
    out = P.oauth_complete(cfg, {
        "login_id": st["login_id"],
        "callback": "https://code.phanthy.com/oauth/code/success?code=good-code&state="
                    + st["state"],
    })
    check("OAuth callback creates account", out.get("ok") and out.get("uid")
          == "phanthy-account-1", out)
    pool = P.pool_for(ACCOUNTS, trigger_auto=False)
    acct = pool.accounts[0]
    check("three distinct Ed25519 keys were generated",
          len({acct.auth[k] for k in ("identity_public", "device_public", "inference_public")}) == 3,
          list(acct.auth))
    check("account_scope comes from profile.account.uuid",
          acct.auth.get("account_scope") == "phanthy-account-1")
    try:
        P.oauth_complete(cfg, {"login_id": "bogus", "callback": "https://x/?code=x&state=y"})
        rejected = False
    except P.PhanthyBadRequest:
        rejected = True
    check("OAuth state mismatch / replay is rejected", rejected)

    print("== refresh_token 保留与设备注册 ==")
    old_refresh = acct.auth["refresh_token"]
    acct.auth["expires_at"] = 0
    acct.ensure_access_token(cfg)
    check("refresh keeps old refresh_token when server omits rotation",
          acct.auth["refresh_token"] == old_refresh and srv.state.get("refresh_calls") == 1,
          (acct.auth.get("refresh_token"), srv.state.get("refresh_calls")))
    acct.ensure_device()
    check("registration records one device with three distinct public keys",
          srv.state.get("registered") == 1
          and len(srv.state["keys"]) == 3
          and len(set(srv.state["keys"].values())) == 3, srv.state.get("keys"))
    check("installationId equals server-derived di_ from identity raw",
          acct.auth["installation_id"] == "di_" + C.b64url_encode(
              hashlib.sha256(C.raw_from_spki(C.b64url_decode(acct.auth["identity_public"]))).digest()))
    check("summary issued short-lived inference token",
          acct.auth.get("inference_token") == "inference-1"
          and srv.state.get("summary_calls") == 1)

    print("== 推理 canonical / 流 ==")
    body = P.build_chat_body({"model": "Phanthy-fast", "stream": True,
                              "messages": [{"role": "user", "content": "hi"}],
                              "tools": [{"type": "function", "function": {
                                  "name": "get_time",
                                  "parameters": {"type": "object", "properties": {}}}}]}, cfg)
    check("chat body is Anthropic messages, stream forced true",
          body.get("model") == "Phanthy-fast" and body.get("stream") is True
          and body.get("messages")[0]["role"] == "user"
          and body["tools"][0]["name"] == "get_time", body)
    stream, chosen, model = P.open_chat(cfg, body, "native-session")
    raw = b"".join(stream)
    check("signed inference call returns converted SSE text + usage",
          b'"content": "OK"' in raw and b'"prompt_tokens": 3' in raw
          and b'"completion_tokens": 1' in raw and srv.state.get("chat_calls") == 1,
          raw[:400])
    check("task_quality preflight runs with a valid ownerKey before chat",
          srv.state.get("task_quality_calls", 0) >= 1, srv.state.get("task_quality_calls"))
    first_ts = srv.state["requests"][-1]["headers"].get("X-Phanthy-Proof-Timestamp")
    check("proof headers include timestamp/nonce/signature",
          first_ts and srv.state["requests"][-1]["headers"].get("X-Phanthy-Proof-Signature"))
    device_header = json.loads(P.pc.b64url_decode(
        srv.state["requests"][-1]["headers"].get("X-Phanthy-Cli-Device") or ""))
    check("x-phanthy-cli-device is a base64url virtual fingerprint JSON",
          device_header.get("cliVersion") == "0.2.21"
          and device_header.get("version") == 1
          and device_header.get("platform") in ("win32", "linux", "darwin"), device_header)

    print("== request_not_authorized 换票重签 ==")
    srv.state["force_403_once"] = True
    before = srv.state.get("summary_calls", 0)
    stream, chosen, model = P.open_chat(cfg, body, "native-session")
    raw = b"".join(stream)
    check("403 request_not_authorized renews inference token and retries",
          b'"content": "OK"' in raw and srv.state.get("summary_calls") == before + 1
          and acct.auth.get("inference_token") == "inference-%d" % (before + 1),
          (before, srv.state.get("summary_calls"), acct.auth.get("inference_token")))
    check("renewal does not regenerate identity/device keys",
          acct.auth.get("registered_at") and srv.state.get("registered") == 1)

    print("== task_quality 失败中止 ==")
    body_string = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    before_chat = srv.state.get("chat_calls", 0)
    srv.state["bad_task_quality"] = True
    aborted = False
    try:
        acct.request_chat(body_string, "Phanthy-fast", "native-session")
    except P.PhanthyUpstreamError as exc:
        aborted = exc.status == 502 and exc.code == "task_quality_ack_invalid"
    finally:
        srv.state.pop("bad_task_quality", None)
    check("invalid task_quality response aborts before /v1/messages",
          aborted and srv.state.get("chat_calls") == before_chat, (aborted, srv.state.get("chat_calls")))

    print("== 错误分类 ==")
    old_wait = cfg.get("busy_wait_seconds", 10.0)
    cfg["busy_wait_seconds"] = 0.0
    for code, expected_cls in ((401, P.PhanthyAuthError),
                               (402, P.PhanthyUpstreamError),
                               (403, P.PhanthyUpstreamError),
                               (429, P.PhanthyUpstreamError),
                               (500, P.PhanthyUpstreamError)):
        srv.state["force_chat_status_once"] = code
        caught = None
        try:
            s, _, _ = P.open_chat(cfg, body, "native-session")
            s.close()
        except P.PhanthyError as exc:
            caught = exc
        ok = isinstance(caught, expected_cls)
        if expected_cls is P.PhanthyUpstreamError:
            ok = ok and caught.status == code
        check("%d is classified as %s and puts the account on cooldown"
              % (code, expected_cls.__name__),
              ok and acct.cool_until > time.time(), (caught, acct.cool_until))
        acct.cool_until = 0.0
        acct.err_count = 0
        acct.needs_relogin = False
        acct._save()
    cfg["busy_wait_seconds"] = old_wait

    print("== 两账号轮换 ==")
    acct.last_used = 0
    acct._save()
    second_doc = copy.deepcopy(acct.auth)
    second_doc.pop("_path", None)
    second_doc.update({"uid": "phanthy-account-2", "name": "Tester Two",
                       "account_scope": "scope-2", "installation_id": "di_second",
                       "last_used": 0})
    P.save_auth(ACCOUNTS, second_doc)
    P.invalidate_pool(ACCOUNTS)
    pool2 = P.pool_for(ACCOUNTS, trigger_auto=False)
    one = pool2.pick("Phanthy-fast")
    if one:
        pool2.acquire(one)
        pool2.note_success(one, "Phanthy-fast")
        pool2.release(one)
    two = pool2.pick("Phanthy-fast")
    check("two healthy accounts rotate on successive selections",
          one and two and one.uid != two.uid, (getattr(one, "uid", None), getattr(two, "uid", None)))
    if two:
        pool2.disable(two.uid)
        after_disable = pool2.pick("Phanthy-fast")
        check("disabled account is not selected", after_disable and after_disable.uid == one.uid,
              getattr(after_disable, "uid", None))
    P.invalidate_pool(ACCOUNTS)

    print("== 设备 409 不绕过 ==")
    _clear()
    srv.state.update({"registered": 0, "summary_calls": 0, "chat_calls": 0,
                      "force_403_once": False, "register_conflict": True})
    cfg = P.load_config(ACCOUNTS)
    _, _, conflict_acct = _login(cfg, srv)
    before_keys = {k: conflict_acct.auth.get(k) for k in
                   ("identity_public", "device_public", "inference_public",
                    "identity_seed", "device_seed", "inference_seed")}
    try:
        conflict_acct.ensure_device()
        blocked = False
    except P.PhanthyConflict:
        blocked = True
    after_keys = {k: conflict_acct.auth.get(k) for k in before_keys}
    check("register 409 marks account disabled and never rotates keys",
          blocked and conflict_acct.disabled and before_keys == after_keys,
          (blocked, conflict_acct.disabled, before_keys, after_keys))

    print("== 输入转换 ==")
    converted = P.build_chat_body({
        "model": "Phanthy-fast", "reasoning_effort": "high", "max_tokens": 100,
        "messages": [{"role": "system", "content": "sys"},
                     {"role": "user", "content": "hi"},
                     {"role": "assistant", "content": "hello",
                      "tool_calls": [{"id": "c1", "type": "function",
                                      "function": {"name": "get_time", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": "c1", "content": "now"}],
    }, cfg)
    check("system/tool blocks and thinking settings are converted",
          converted.get("system") == [{"type": "text", "text": "sys",
                                       "cache_control": {"type": "ephemeral"}}]
          and converted.get("max_tokens") == 16000
          and converted.get("thinking") == {"type": "adaptive"}
          and converted.get("output_config") == {"effort": "high"}
          and any(b.get("type") == "tool_use" for b in converted["messages"][1]["content"])
          and any(b.get("type") == "tool_result" for b in converted["messages"][2]["content"]),
          converted)
    check("last two messages receive ephemeral cache_control",
          converted["messages"][-1]["content"][-1].get("cache_control") ==
          {"type": "ephemeral"}
          and converted["messages"][-2]["content"][-1].get("cache_control") ==
          {"type": "ephemeral"}, converted["messages"][-2:])
    off = P.build_chat_body({
        "model": "Phanthy-fast", "reasoning_effort": "off",
        "messages": [{"role": "user", "content": "hi"}],
    }, cfg)
    check("effort off removes thinking settings",
          "thinking" not in off and "output_config" not in off, off)
    med = P.build_chat_body({
        "model": "Phanthy-fast", "reasoning_effort": "med",
        "messages": [{"role": "user", "content": "hi"}],
    }, cfg)
    check("effort aliases normalize to the 0.2.21 vocabulary",
          med.get("output_config") == {"effort": "medium"}, med)
finally:
    srv.state.pop("register_conflict", None)
    stop_server(srv)
    restore()

print("\nRESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
