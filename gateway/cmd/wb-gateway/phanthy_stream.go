package main

import "strings"

type phanthyStreamTool struct {
	index     int
	id        string
	name      string
	arguments strings.Builder
}

type phanthyStreamState struct {
	inputTokens  int
	outputTokens int
	finish       string
	tools        []*phanthyStreamTool
	current      *phanthyStreamTool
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
		p.usage = providerObject{
			"prompt_tokens":     float64(st.inputTokens),
			"completion_tokens": float64(st.outputTokens),
			"total_tokens":      float64(st.inputTokens + st.outputTokens),
		}
		return p.phanthyEmit(out, st.finish), false, nil
	}
	return nil, false, nil
}
