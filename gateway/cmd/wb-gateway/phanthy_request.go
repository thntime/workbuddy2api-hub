package main

import (
	"encoding/json"
	"strings"
)

func phanthyRequestedEffort(body providerObject) string {
	raw := strings.TrimSpace(chatString(body["reasoning_effort"]))
	if raw == "" {
		if reasoning := chatMap(body["reasoning"]); reasoning != nil {
			raw = strings.TrimSpace(chatString(reasoning["effort"]))
		}
	}
	if raw == "" {
		return ""
	}
	switch strings.ToLower(raw) {
	case "none", "off", "disabled":
		return ""
	case "medium", "med":
		return "medium"
	case "xhigh", "extra_high":
		return "xhigh"
	case "low", "high", "max":
		return strings.ToLower(raw)
	default:
		return "high"
	}
}

func phanthyContentBlocks(content any) ([]any, error) {
	if content == nil {
		return []any{}, nil
	}
	if text, ok := content.(string); ok {
		return []any{map[string]any{"type": "text", "text": text}}, nil
	}
	parts, ok := content.([]any)
	if !ok {
		return nil, errProviderInput
	}
	blocks := make([]any, 0, len(parts))
	for _, part := range parts {
		p := chatMap(part)
		if p == nil {
			continue
		}
		switch p["type"] {
		case "text", "input_text", "output_text":
			text, _ := p["text"].(string)
			blocks = append(blocks, map[string]any{"type": "text", "text": text})
		case "image_url", "input_image", "image":
			blocks = append(blocks, map[string]any{"type": "text", "text": "[image omitted]"})
		}
	}
	return blocks, nil
}

func phanthyToolUse(call any) map[string]any {
	c := chatMap(call)
	if c == nil {
		return nil
	}
	fn := chatMap(c["function"])
	name := chatString(fn["name"])
	args := map[string]any{}
	raw := fn["arguments"]
	switch value := raw.(type) {
	case string:
		var parsed any
		if json.Unmarshal([]byte(value), &parsed) == nil {
			if obj, ok := parsed.(map[string]any); ok {
				args = obj
			}
		}
	case map[string]any:
		args = value
	}
	id := chatString(c["id"])
	if id == "" {
		id, _ = phanthyRequestID()
	}
	return map[string]any{"type": "tool_use", "id": id, "name": name, "input": args}
}

// phanthyAnthropicBody 把通用 provider 计划转换成 Phanthy 的 Anthropic
// Messages 请求。结构逐项对齐 backend/wb_phanthy._chat_to_anthropic；
// 这里只接受文本模型，图片与 Python 一样降级为占位文本。
func phanthyAnthropicBody(generic providerObject, model, accountsDir string) (providerObject, error) {
	var system []string
	out := make([]any, 0, len(chatList(generic["messages"])))
	for _, raw := range chatList(generic["messages"]) {
		m := chatMap(raw)
		if m == nil {
			continue
		}
		role := chatString(m["role"])
		content := m["content"]
		if role == "system" || role == "developer" {
			if text, ok := content.(string); ok {
				system = append(system, text)
			} else if parts, ok := content.([]any); ok {
				for _, part := range parts {
					if p := chatMap(part); p != nil {
						system = append(system, chatString(p["text"]))
					}
				}
			}
			continue
		}
		if role == "tool" {
			value := content
			if value == nil {
				value = ""
			}
			block := map[string]any{"type": "tool_result", "tool_use_id": chatString(m["tool_call_id"]), "content": value}
			merged := false
			if len(out) > 0 {
				last := chatMap(out[len(out)-1])
				if last != nil && last["role"] == "user" {
					if blocks, ok := last["content"].([]any); ok && len(blocks) > 0 {
						all := true
						for _, existing := range blocks {
							if chatString(chatMap(existing)["type"]) != "tool_result" {
								all = false
								break
							}
						}
						if all {
							last["content"] = append(blocks, block)
							merged = true
						}
					}
				}
			}
			if !merged {
				out = append(out, map[string]any{"role": "user", "content": []any{block}})
			}
			continue
		}
		blocks, err := phanthyContentBlocks(content)
		if err != nil {
			return nil, err
		}
		if role == "assistant" {
			for _, call := range chatList(m["tool_calls"]) {
				if use := phanthyToolUse(call); use != nil {
					blocks = append(blocks, use)
				}
			}
		}
		if len(blocks) == 0 {
			blocks = []any{map[string]any{"type": "text", "text": ""}}
		}
		out = append(out, map[string]any{"role": role, "content": blocks})
	}
	if len(out) == 0 {
		return nil, errProviderInput
	}
	// 与 Python 一致：最后两条消息的末块以及前两条 system 块加 ephemeral 缓存提示。
	start := len(out) - 2
	if start < 0 {
		start = 0
	}
	for i := start; i < len(out); i++ {
		m := chatMap(out[i])
		blocks, _ := m["content"].([]any)
		if len(blocks) == 0 {
			continue
		}
		last := chatMap(blocks[len(blocks)-1])
		if last != nil && last["cache_control"] == nil {
			last["cache_control"] = map[string]any{"type": "ephemeral"}
		}
	}
	limit := 128000
	if spec, ok := phanthyModelSpecFor(accountsDir, model); ok && spec.MaxTokens > 0 {
		limit = spec.MaxTokens
	}
	if limit > 128000 {
		limit = 128000
	}
	request := providerObject{
		"model": model, "messages": out, "max_tokens": limit, "stream": true,
	}
	if len(system) > 0 {
		var sys []any
		for _, text := range system {
			if text != "" {
				sys = append(sys, map[string]any{"type": "text", "text": text})
			}
		}
		for i := 0; i < len(sys) && i < 2; i++ {
			block := chatMap(sys[i])
			if block != nil && block["cache_control"] == nil {
				block["cache_control"] = map[string]any{"type": "ephemeral"}
			}
		}
		if len(sys) > 0 {
			request["system"] = sys
		}
	}
	for _, pair := range [][2]string{{"temperature", "temperature"}, {"top_p", "top_p"}, {"stop", "stop_sequences"}} {
		if value, ok := generic[pair[0]]; ok && value != nil {
			request[pair[1]] = value
		}
	}
	if toolsRaw := chatList(generic["tools"]); len(toolsRaw) > 0 {
		converted := make([]any, 0, len(toolsRaw))
		for _, raw := range toolsRaw {
			tool := chatMap(raw)
			fn := chatMap(tool["function"])
			if fn == nil || chatString(fn["name"]) == "" {
				continue
			}
			params := fn["parameters"]
			if params == nil {
				params = map[string]any{"type": "object", "properties": map[string]any{}}
			}
			converted = append(converted, map[string]any{
				"name": chatString(fn["name"]), "description": chatString(fn["description"]),
				"input_schema": params,
			})
		}
		if len(converted) > 0 {
			request["tools"] = converted
			choice := generic["tool_choice"]
			switch c := choice.(type) {
			case nil:
				request["tool_choice"] = map[string]any{"type": "auto"}
			case string:
				switch c {
				case "auto":
					request["tool_choice"] = map[string]any{"type": "auto"}
				case "required":
					request["tool_choice"] = map[string]any{"type": "any"}
				}
			case map[string]any:
				if c["type"] == "function" {
					if name := chatString(chatMap(c["function"])["name"]); name != "" {
						request["tool_choice"] = map[string]any{"type": "tool", "name": name}
					}
				} else if c["type"] == "tool" {
					if name := chatString(c["name"]); name != "" {
						request["tool_choice"] = map[string]any{"type": "tool", "name": name}
					}
				}
			}
		}
	}
	if effort := phanthyRequestedEffort(generic); effort != "" {
		request["thinking"] = map[string]any{"type": "adaptive"}
		request["output_config"] = map[string]any{"effort": effort}
	}
	return request, nil
}
