# -*- coding: utf-8 -*-
"""QuWork 模型目录与聊天域：模型元数据、思考开关、SSE 包装、open_chat。

结构评审 Step 4 自 wb_quwork 单文件拆出；只依赖 accounts/transport/errors。
"""
import json
import socket
import time
import urllib.error
import urllib.request

import wb_outlet_limits

from .accounts import REALM, ensure_llm_token, pool_for
from .errors import (
    QuWorkAuthError,
    QuWorkBadRequest,
    QuWorkBusy,
    QuWorkError,
    QuWorkUpstreamError,
    QuWorkUnavailable,
)
from .transport import (
    CHAT_PATH,
    LLM_BASE,
    WEB_VERSION,
    _DEFAULT_LLM_BASE,
    _DEFAULT_WEB_VERSION,
    _configured,
    _http_error_text,
    _open_url,
    _web_headers,
)

DEFAULT_MODEL = "deepseek-flash"
MODELS_PATH = "/v1/models"

# 与 dsh-connect-quwork lib/host.js 的 MODELS 一致（2026-12-03 @0cfdc1e）。
MODEL_SPECS = (
    {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash", "contextWindow": 1000000,
     "maxTokens": 384000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "deepseek-v4-pro", "name": "DeepSeek-V4-Pro", "contextWindow": 1000000,
     "maxTokens": 384000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "deepseek-v4-flash", "name": "DeepSeek-V4-Flash", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "glm-5.3-flash", "name": "GLM-5.3-Flash", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "glm-5.2", "name": "GLM-5.2", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "kimi-k2.7-code", "name": "Kimi-K2.7-Code", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"]},
    {"id": "kimi-k3", "name": "Kimi-K3", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"]},
    {"id": "qwen3.8-max", "name": "Qwen3.8-Max", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "qwen3.8-flash", "name": "Qwen3.8-Flash", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "qwen3.7-plus", "name": "Qwen3.7-Plus", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text", "image"],
     "reasoningEfforts": ["off", "low", "high", "max"]},
    {"id": "MiniMax-M2.5", "name": "MiniMax-M2.5", "contextWindow": 1000000,
     "maxTokens": 32768, "input": ["text"]},
    {"id": "Doubao-Seed-2.0-Code", "name": "Doubao-Seed-2.0-Code", "contextWindow": 1000000,
     "maxTokens": 128000, "input": ["text"]},
)
MODEL_IDS = tuple(m["id"] for m in MODEL_SPECS)
_MODEL_BY_LOWER = {m["id"].lower(): m for m in MODEL_SPECS}


# ---------------------------------------------------------------------------
# 模型目录
# ---------------------------------------------------------------------------

def _format_model_entry(spec, now=None):
    now = int(time.time()) if now is None else int(now)
    inputs = list(spec.get("input") or ["text"])
    vision = "image" in inputs
    efforts = list(spec.get("reasoningEfforts") or [])
    entry = {
        "id": spec["id"],
        "object": "model",
        "created": now,
        "owned_by": REALM,
        "provider": REALM,
        "name": spec.get("name") or spec["id"],
        "visible": True,
        "capabilities": {"vision": vision, "tool_calls": True,
                         "reasoning": bool(efforts)},
        "supports_vision": vision,
        "supports_images": vision,
        "supports_reasoning": bool(efforts),
        "supports_tool_calls": True,
        "vision": vision,
        "multimodal": vision,
        "abilities": {"vision": vision, "functionCall": True,
                      "function_call": True, "reasoning": bool(efforts)},
        "input_modalities": inputs,
        "output_modalities": ["text"],
        "modalities": {"input": inputs, "output": ["text"]},
        "architecture": {"input_modalities": inputs,
                         "output_modalities": ["text"],
                         "modality": "+".join(inputs) + "->text"},
        "context_window": int(spec.get("contextWindow") or 0),
        "context_length": int(spec.get("contextWindow") or 0),
        "max_input_tokens": int(spec.get("contextWindow") or 0),
        "max_tokens": int(spec.get("maxTokens") or 0),
        "max_output_tokens": int(spec.get("maxTokens") or 0),
        "max_completion_tokens": int(spec.get("maxTokens") or 0),
        "max_output": int(spec.get("maxTokens") or 0),
    }
    if efforts:
        entry["reasoning_efforts"] = efforts
        entry["reasoning_can_disable"] = "off" in efforts
    return entry


def model_entries(config):
    now = int(time.time())
    return [_format_model_entry(spec, now) for spec in MODEL_SPECS]


def models_meta(config):
    directory = config.get("accounts_dir") if isinstance(config, dict) else config
    pool = pool_for(directory, trigger_auto=False)
    return {
        "source": "quwork",
        "fetched_at": int(time.time()),
        "stale": False,
        "accounts": len(pool.accounts),
    }


def invalidate_models():
    return None


def invalidate_overview():
    return None


def refresh_models(config):
    return {"ok": True, "count": len(MODEL_IDS)}


# ---------------------------------------------------------------------------
# Chat：请求体、思考开关、SSE 包装
# ---------------------------------------------------------------------------

def _thinking_fields(model_id, effort):
    """dsh-connect-quwork 实测的思考开关写法。"""
    mid = str(model_id or "").lower()
    if mid.startswith("deepseek"):
        fam = "deepseek"
    elif mid.startswith("glm"):
        fam = "glm"
    elif mid.startswith("qwen"):
        fam = "qwen"
    else:
        return {}
    e = str(effort or "").strip().lower()
    if e in ("off", "none", "disabled"):
        return {"thinking": {"type": "disabled"}}
    if e in ("", "auto", "default"):
        return {}
    out = {"thinking": {"type": "enabled"}}
    if fam in ("deepseek", "qwen"):
        wire = {"low": "low", "high": "high", "max": "max", "xhigh": "high"}.get(e)
        if wire:
            out["reasoning_effort"] = wire
    return out


def build_chat_body(payload, config=None):
    """把 hub 的 OpenAI chat 请求变成送 QuWork 网关的 body。"""
    body = dict(payload or {})
    body["stream"] = True
    if not str(body.get("model") or "").strip():
        body["model"] = DEFAULT_MODEL
    for key in [k for k in body if str(k).startswith("_")]:
        body.pop(key, None)
    body.pop("store", None)
    effort = body.pop("reasoning_effort", None)
    if effort is None:
        effort = body.pop("reasoning", None)
    if effort is not None:
        body.update(_thinking_fields(body.get("model"), effort))
        wire = str(effort).strip().lower()
        if (wire in ("low", "high", "max", "xhigh")
                and str(body.get("model", "")).lower().startswith(("deepseek", "qwen"))):
            body["reasoning_effort"] = "high" if wire == "xhigh" else wire
    if isinstance(body.get("thinking"), dict) and body["thinking"].get("type"):
        pass
    if not body.get("stream_options"):
        body["stream_options"] = {"include_usage": True}
    if not body.get("messages"):
        body["messages"] = []
    return body


class QuWorkStream(object):
    """包装 llm.quwork.cn 的 OpenAI SSE，兼容 wb_proxy 的消费契约。

    底层 resp 由 _client_chat_once 按 acct.proxy 打开：持流期间这条连接一直
    走该代理；需要重开流时网关会重新走 open_chat -> _client_chat_once，按
    当时的 acct.proxy 新建连接（本类没有独立的 reconnect 方法）。
    """

    def __init__(self, raw, model, acct, pool):
        self.raw = raw
        self.model = model
        self.acct = acct
        self.pool = pool
        self._done = False
        self._closed = False
        self._finish_sent = False
        self._usage = None
        self._created = int(time.time())

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.raw.close()
        except Exception:
            pass
        try:
            self.pool.release(self.acct)
        except Exception:
            pass

    def _chunk(self, delta, finish=None, usage=None):
        payload = {
            "id": "chatcmpl-quwork",
            "object": "chat.completion.chunk",
            "created": self._created,
            "model": self.model,
            "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        }
        if usage is not None:
            payload["usage"] = usage
        return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")

    def __iter__(self):
        try:
            while not self._done:
                line = self.raw.readline()
                if not line:
                    break
                if isinstance(line, bytes):
                    text_line = line.decode("utf-8", "replace")
                else:
                    text_line = str(line)
                stripped = text_line.strip()
                if not stripped.startswith("data:"):
                    continue
                data = stripped[5:].strip()
                if not data:
                    continue
                if data == "[DONE]":
                    self._done = True
                    break
                try:
                    payload = json.loads(data)
                except Exception:
                    continue
                if not isinstance(payload, dict):
                    continue
                if isinstance(payload.get("error"), dict):
                    err = payload["error"]
                    raise QuWorkUpstreamError(
                        str(err.get("message") or data)[:300], status=502)
                usage = payload.get("usage")
                if isinstance(usage, dict):
                    self._usage = usage
                choices = payload.get("choices")
                if isinstance(choices, list) and choices:
                    choice = choices[0] if isinstance(choices[0], dict) else {}
                    if choice.get("finish_reason"):
                        self._finish_sent = True
                yield ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")
        finally:
            pass
        if not self._finish_sent:
            yield self._chunk({"content": ""}, "stop")
        if self._usage:
            yield ("data: " + json.dumps({
                "id": "chatcmpl-quwork", "object": "chat.completion.chunk",
                "created": self._created, "model": self.model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                "usage": self._usage,
            }, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"


def _raise_http(exc):
    message = _http_error_text(exc)
    if exc.code in (401, 403):
        raise QuWorkAuthError("QuWork 网关鉴权失败：%s" % message)
    if exc.code in (400, 422):
        raise QuWorkBadRequest("QuWork 网关拒绝请求：%s" % message)
    if exc.code == 429:
        raise QuWorkUpstreamError("QuWork 网关限流：%s" % message, status=429,
                                   code="RATE_LIMIT")
    raise QuWorkUpstreamError("QuWork 网关 HTTP %d: %s" % (exc.code, message),
                              status=exc.code)


def _client_chat_once(acct, body, config, requested_model):
    url = _configured("LLM_BASE", _DEFAULT_LLM_BASE, globals()).rstrip("/") + CHAT_PATH
    token = ensure_llm_token(acct, config)
    headers = _web_headers(token, json_body=True, accept="text/event-stream")
    headers["x-quwork-chat-t"] = str(int(time.time()))
    headers["x-quwork-chat-v"] = _configured("WEB_VERSION", _DEFAULT_WEB_VERSION, globals())
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        resp = _open_url(
            req, float(config.get("stream_timeout_seconds", 600.0)),
            proxy=getattr(acct, "proxy", ""))
    except urllib.error.HTTPError as exc:
        _raise_http(exc)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
            OSError) as exc:
        raise QuWorkUnavailable("连不上 QuWork 网关：%s" % (exc,))
    ctype = str(resp.headers.get("Content-Type") or "").lower()
    if "event-stream" not in ctype:
        try:
            text = resp.read(8 * 1024 * 1024).decode("utf-8", "replace")
        finally:
            try:
                resp.close()
            except Exception:
                pass
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = {}
        if isinstance(parsed, dict) and parsed.get("error"):
            err = parsed["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise QuWorkUpstreamError(str(msg)[:300], status=502)
        # 非流的 JSON 也包成 SSE，复用同一个返回路径
        import io
        data = json.dumps(parsed if isinstance(parsed, dict) else {"error": text[:200]},
                          ensure_ascii=False)
        sse = "data: " + data + "\n\ndata: [DONE]\n\n"
        return QuWorkStream(io.BytesIO(sse.encode("utf-8")), requested_model, acct, acct.pool)
    return QuWorkStream(resp, requested_model, acct, acct.pool)


def _is_auth_error(exc):
    return isinstance(exc, QuWorkAuthError) or (getattr(exc, "status", 0) in (401, 403))


def open_chat(config, body, session_key=None, allowed_accounts=None):
    pool = pool_for(config["accounts_dir"])
    try:
        from .rewards import rescue_low_credit
        rescue_low_credit(config, pool)
    except Exception:
        pass
    requested_model = str(body.get("model") or DEFAULT_MODEL)
    exclude = set()
    last_error = None
    wait_budget = float(config.get("busy_wait_seconds", 1000.0))
    wait_deadline = time.time() + wait_budget
    max_rounds = max(3, len(pool.accounts) + 1)
    rounds = 0
    while rounds < max_rounds:
        acct = pool.pick(model=requested_model, session_key=session_key,
                         exclude=exclude, allowed_accounts=allowed_accounts)
        if acct is None:
            busy = pool.busy_accounts(exclude=exclude, allowed_accounts=allowed_accounts,
                                      model=requested_model)
            remaining = wait_deadline - time.time()
            if busy and remaining > 0.05:
                pool.wait_for_slot(min(remaining, 0.5))
                continue
            if busy and last_error is None:
                raise QuWorkBusy("QuWork %d 个账号并发已满，请稍后重试" % len(busy))
            break
        if not pool.acquire(acct):
            continue
        rounds += 1
        try:
            stream = _client_chat_once(acct, body, config, requested_model)
            pool.note_success(acct, model=requested_model)
            acct.mark_model_usable(requested_model)
            if session_key:
                pool.bind_session(session_key, acct.uid)
            return stream, acct, requested_model
        except QuWorkAuthError as exc:
            pool.release(acct)
            pool.note_auth_failure(acct, str(exc))
            exclude.add(acct.uid)
            last_error = exc
        except QuWorkBadRequest as exc:
            pool.release(acct)
            last_error = exc
            raise
        except QuWorkUpstreamError as exc:
            pool.release(acct)
            status = int(getattr(exc, "status", 0) or 0)
            text = str(exc).lower()
            if status == 429 and any(k in text for k in (
                    "insufficient", "余额不足", "积分不足", "额度不足", "余额耗尽",
                    "积分耗尽", "额度已用完", "quota_exceeded")):
                acct.mark_credit_exhausted()
            if status == 429:
                pool.note_error(acct, str(exc), soft=True)
            elif status in (401, 403):
                pool.note_auth_failure(acct, str(exc))
            else:
                acct.mark_model_unusable(requested_model, str(exc)[:160])
                pool.note_error(acct, str(exc))
            exclude.add(acct.uid)
            last_error = exc
        except Exception as exc:
            pool.release(acct)
            raise
        try:
            pool.release(acct)
        except Exception:
            pass
    if last_error is not None:
        raise last_error
    limit_blocked = []
    now = time.time()
    for acct in list(pool.accounts):
        if acct.uid in exclude or acct.disabled or acct.needs_relogin:
            continue
        if acct.cool_until > now:
            continue
        reason = wb_outlet_limits.guard_reason(acct, requested_model)
        if reason:
            limit_blocked.append("%s 已达%s" % (
                acct.nickname,
                wb_outlet_limits.REASON_LABELS.get(reason, reason)))
    if limit_blocked:
        raise QuWorkBusy(
            "QuWork 全部账号已达本地账号限额：" + "；".join(limit_blocked[:2]))
    raise RuntimeError("no usable account for %s" % requested_model)
