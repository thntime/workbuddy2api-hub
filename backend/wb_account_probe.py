# -*- coding: utf-8 -*-
"""账号测试用的最小真模型探活工具（不依赖第三方库）。"""
import json


def choose_model(models, requested=""):
    """从账号目录里选测试模型：优先 DeepSeek 系，其次调用方指定/首个可用模型。"""
    ids = []
    for item in models or ():
        if isinstance(item, dict):
            mid = str(item.get("id") or item.get("name") or "").strip()
        else:
            mid = str(item or "").strip()
        if mid and mid.lower() not in [x.lower() for x in ids]:
            ids.append(mid)
    wanted = str(requested or "").strip()
    if wanted:
        for mid in ids:
            if mid.lower() == wanted.lower():
                return mid
        return ""
    for mid in ids:
        if "deepseek" in mid.lower():
            return mid
    return ids[0] if ids else ""


def consume_stream(stream, max_chunks=32, max_bytes=262144):
    """读一小段 OpenAI 兼容 SSE，确认真的收到了 choice/文本后立即停。

    返回 (ok, reply, saw_done)。错误帧或空流都判失败；调用方负责 finally close。
    """
    reply = []
    saw_choice = False
    saw_done = False
    chunks = 0
    used = 0
    for chunk in stream:
        chunks += 1
        text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)
        used += len(text)
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                saw_done = True
                break
            try:
                obj = json.loads(data)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("error"):
                raise RuntimeError(str(obj.get("error"))[:200])
            choices = obj.get("choices") or []
            if not choices:
                continue
            saw_choice = True
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta") or choice.get("message") or {}
                if not isinstance(delta, dict):
                    continue
                for key in ("content", "reasoning_content"):
                    val = delta.get(key)
                    if isinstance(val, str) and val:
                        reply.append(val)
        if saw_done or len(reply) >= 8 or used >= max_bytes or chunks >= max_chunks:
            break
    return bool(saw_choice or reply), "".join(reply).strip()[:200], saw_done
