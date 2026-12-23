package main

import "strings"

type phanthyStreamTool struct {
	index     int
	id        string
	name      string
	arguments strings.Builder
}

type phanthyStreamState struct {
	inputTokens         int
	outputTokens        int
	cacheReadTokens     int
	cacheWriteTokens    int
	billingPromptTokens int
	finish              string
	tools               []*phanthyStreamTool
	current             *phanthyStreamTool
}

func phanthyStopReason(raw string) string {
	switch raw {
	case "end_turn", "stop_sequence":
		return "stop"
	case "max_tokens", "model_context_window_exceeded":
		return "length"
	case "tool_use":
		return "tool_calls"
	case "refusal":
		return "content_filter"
	default:
		return "stop"
	}
}

func (p *providerStream) phanthyEmit(delta providerObject, finish any) providerObject {
	if len(delta) > 0 {
		p.seen = true
	}
	if chatString(finish) != "" {
		p.finished = true
	}
	return providerObject{
		"object":  "chat.completion.chunk",
		"choices": []any{providerObject{"index": 0, "delta": delta, "finish_reason": finish}},
	}
}

// phanthyChunk 把 Anthropic Messages SSE 事件适配为 Go 网关内部统一的
// OpenAI chat.completion.chunk 形状；translateNative 再把它转成客户端请求的
// Chat / Responses / Messages。工具参数在 message_stop 时一次发出，与
// backend/wb_phanthy.PhanthyStream 的已验证行为一致。
func (p *providerStream) phanthyChunk(obj providerObject) (providerObject, bool, error) {
	if p.phanthy == nil {
		p.phanthy = &phanthyStreamState{}
	}
	st := p.phanthy
	switch chatString(obj["type"]) {
	case "message_start":
		if message := chatMap(obj["message"]); message != nil {
			if usage := chatMap(message["usage"]); usage != nil {
				st.inputTokens = int(chatNumber(usage["input_tokens"]))
				st.phanthyCacheUsage(usage)
			}
		}
	case "content_block_start":
		block := chatMap(obj["content_block"])
		if block == nil {
			return nil, false, nil
		}
		switch chatString(block["type"]) {
		case "tool_use":
			id := chatString(block["id"])
			if id == "" {
				id, _ = phanthyRequestID()
			}
			tool := &phanthyStreamTool{index: len(st.tools), id: id, name: chatString(block["name"])}
			st.tools = append(st.tools, tool)
			st.current = tool
		case "thinking":
			if text := chatString(block["thinking"]); text != "" {
				return p.phanthyEmit(providerObject{"role": "assistant", "reasoning_content": text}, nil), false, nil
			}
		}
	case "content_block_delta":
		delta := chatMap(obj["delta"])
		switch chatString(delta["type"]) {
		case "text_delta":
			if text := chatString(delta["text"]); text != "" {
				return p.phanthyEmit(providerObject{"role": "assistant", "content": text}, nil), false, nil
			}
		case "thinking_delta":
			if text := chatString(delta["thinking"]); text != "" {
				return p.phanthyEmit(providerObject{"role": "assistant", "reasoning_content": text}, nil), false, nil
			}
		case "input_json_delta":
			if st.current != nil {
				st.current.arguments.WriteString(chatString(delta["partial_json"]))
			}
		}
	case "content_block_stop":
		st.current = nil
	case "message_delta":
		if delta := chatMap(obj["delta"]); delta != nil {
			if reason := chatString(delta["stop_reason"]); reason != "" {
				st.finish = phanthyStopReason(reason)
			}
		}
		if usage := chatMap(obj["usage"]); usage != nil {
			if v, ok := usage["output_tokens"].(float64); ok {
				st.outputTokens = int(v)
			}
			if _, ok := usage["input_tokens"]; ok {
				st.inputTokens = int(chatNumber(usage["input_tokens"]))
			}
			st.phanthyCacheUsage(usage)
		}
	case "message_stop":
		out := providerObject{}
		if len(st.tools) > 0 {
			calls := make([]any, 0, len(st.tools))
			for _, tool := range st.tools {
				args := tool.arguments.String()
				if args == "" {
					args = "{}"
				}
				calls = append(calls, map[string]any{
					"index": tool.index, "id": tool.id, "type": "function",
					"function": map[string]any{"name": tool.name, "arguments": args},
				})
			}
			out["role"] = "assistant"
			out["tool_calls"] = calls
			st.finish = "tool_calls"
		}
		if st.finish == "" {
			st.finish = "stop"
		}
		promptTokens := st.billingPromptTokens
		if promptTokens <= 0 {
			promptTokens = st.inputTokens + st.cacheReadTokens + st.cacheWriteTokens
		}
		usage := providerObject{
			"prompt_tokens":     float64(promptTokens),
			"completion_tokens": float64(st.outputTokens),
			"total_tokens":      float64(promptTokens + st.outputTokens),
		}
		if st.cacheReadTokens > 0 {
			usage["cached_tokens"] = float64(st.cacheReadTokens)
			usage["cache_read_input_tokens"] = float64(st.cacheReadTokens)
			usage["prompt_cache_hit_tokens"] = float64(st.cacheReadTokens)
			usage["prompt_tokens_details"] = providerObject{"cached_tokens": float64(st.cacheReadTokens)}
		}
		if st.cacheWriteTokens > 0 {
			usage["prompt_cache_write_tokens"] = float64(st.cacheWriteTokens)
		}
		normalizeChatUsage(usage)
		p.usage = usage
		return p.phanthyEmit(out, st.finish), false, nil
	}
	return nil, false, nil
}

// phanthyCacheUsage 记录 Anthropic usage 的缓存读写字段。上游把
// cache_read_input_tokens / cache_creation_input_tokens 放在 message_delta，
// 且 message_delta 的 input_tokens 才是最终未缓存输入；message_start 的
// input_tokens 只是初始估算。两者都要解析，不能只取 output_tokens。
func (st *phanthyStreamState) phanthyCacheUsage(usage providerObject) {
	if usage == nil {
		return
	}
	if v, ok := usage["cache_read_input_tokens"]; ok {
		st.cacheReadTokens = int(chatNumber(v))
	}
	if v, ok := usage["cache_creation_input_tokens"]; ok {
		st.cacheWriteTokens = int(chatNumber(v))
	}
	if billing := chatMap(usage["billing_usage"]); billing != nil {
		if openai := chatMap(billing["openai_usage"]); openai != nil {
			if v, ok := openai["prompt_tokens"]; ok {
				st.billingPromptTokens = int(chatNumber(v))
			}
			if st.cacheReadTokens == 0 {
				if details := chatMap(openai["prompt_tokens_details"]); details != nil {
					st.cacheReadTokens = int(chatNumber(details["cached_tokens"]))
				}
			}
		}
	}
}
