package main

import (
	"strings"
	"time"
)

// QuWork 的模型目录是网页端固定下发的 12 项，不依赖 provider-catalog 缓存。
// 字段与 backend/wb_quwork/chat.py 的 MODEL_SPECS 保持一致。
type quworkModelSpec struct {
	ID            string
	Name          string
	ContextWindow int
	MaxTokens     int
	Vision        bool
	Reasoning     bool
}

var quworkModelSpecs = []quworkModelSpec{
	{ID: "deepseek-flash", Name: "DeepSeek-V4.1-Flash", ContextWindow: 1000000, MaxTokens: 384000, Vision: true, Reasoning: true},
	{ID: "deepseek-v4-pro", Name: "DeepSeek-V4-Pro", ContextWindow: 1000000, MaxTokens: 384000, Reasoning: true},
	{ID: "deepseek-v4-flash", Name: "DeepSeek-V4-Flash", ContextWindow: 1000000, MaxTokens: 128000, Reasoning: true},
	{ID: "glm-5.3-flash", Name: "GLM-5.3-Flash", ContextWindow: 1000000, MaxTokens: 128000, Vision: true, Reasoning: true},
	{ID: "glm-5.2", Name: "GLM-5.2", ContextWindow: 1000000, MaxTokens: 128000, Reasoning: true},
	{ID: "kimi-k2.7-code", Name: "Kimi-K2.7-Code", ContextWindow: 1000000, MaxTokens: 128000},
	{ID: "kimi-k3", Name: "Kimi-K3", ContextWindow: 1000000, MaxTokens: 128000},
	{ID: "qwen3.8-max", Name: "Qwen3.8-Max", ContextWindow: 1000000, MaxTokens: 128000, Reasoning: true},
	{ID: "qwen3.8-flash", Name: "Qwen3.8-Flash", ContextWindow: 1000000, MaxTokens: 128000, Vision: true, Reasoning: true},
	{ID: "qwen3.7-plus", Name: "Qwen3.7-Plus", ContextWindow: 1000000, MaxTokens: 128000, Vision: true, Reasoning: true},
	{ID: "MiniMax-M2.5", Name: "MiniMax-M2.5", ContextWindow: 1000000, MaxTokens: 32768},
	{ID: "Doubao-Seed-2.0-Code", Name: "Doubao-Seed-2.0-Code", ContextWindow: 1000000, MaxTokens: 128000},
}

func quworkModelIDs() []string {
	out := make([]string, 0, len(quworkModelSpecs))
	for _, spec := range quworkModelSpecs {
		out = append(out, spec.ID)
	}
	return out
}

// quworkCatalogMetadata 转成 catalogModelEntry 认识的元数据形状。
// ownedBy/quwork 是 Go 侧补充标记：前者让 /v1/models 保留出口归属，
// 后者跳过 catalogModelEntry 里仅适用于 WorkBuddy glm-5.3-flash 的视觉修正。
func quworkCatalogMetadata() (map[string]map[string]any, map[string]any) {
	meta := make(map[string]map[string]any, len(quworkModelSpecs))
	for _, spec := range quworkModelSpecs {
		row := map[string]any{
			"name":              spec.Name,
			"maxInputTokens":    spec.ContextWindow,
			"maxOutputTokens":   spec.MaxTokens,
			"supportsImages":    spec.Vision,
			"supportsToolCall":  true,
			"supportsReasoning": spec.Reasoning,
			"ownedBy":           "quwork",
			"quwork":            true,
		}
		if spec.Reasoning {
			row["reasoning"] = map[string]any{
				"supportedEfforts":   []string{"off", "low", "high", "max"},
				"canDisableThinking": true,
			}
		}
		meta[strings.ToLower(spec.ID)] = row
	}
	source := map[string]any{"source": "quwork", "fetched_at": time.Now().Unix(), "stale": false}
	return meta, source
}

// applyQuWorkThinking 复刻 Python build_chat_body/_thinking_fields 的思考开关：
// deepseek/qwen/glm 用 thinking 对象，deepseek/qwen 另带 reasoning_effort；
// 其它家族丢弃 reasoning_effort。客户端自带 thinking 时保留（显式 effort 覆盖它）。
func applyQuWorkThinking(dst, body providerObject, model string) {
	if value, ok := body["thinking"]; ok && value != nil {
		dst["thinking"] = value
	}
	effort := strings.TrimSpace(chatString(dst["reasoning_effort"]))
	if effort == "" {
		if value, ok := body["reasoning"].(string); ok {
			effort = strings.TrimSpace(value)
		}
	}
	delete(dst, "reasoning_effort")
	lower := strings.ToLower(strings.TrimSpace(model))
	family := ""
	switch {
	case strings.HasPrefix(lower, "deepseek"):
		family = "deepseek"
	case strings.HasPrefix(lower, "glm"):
		family = "glm"
	case strings.HasPrefix(lower, "qwen"):
		family = "qwen"
	}
	wire := strings.ToLower(effort)
	if family == "" || wire == "" || wire == "auto" || wire == "default" {
		return
	}
	if wire == "off" || wire == "none" || wire == "disabled" {
		dst["thinking"] = providerObject{"type": "disabled"}
		return
	}
	dst["thinking"] = providerObject{"type": "enabled"}
	if family != "deepseek" && family != "qwen" {
		return
	}
	switch wire {
	case "low":
		dst["reasoning_effort"] = "low"
	case "high":
		dst["reasoning_effort"] = "high"
	case "max":
		dst["reasoning_effort"] = "max"
	case "xhigh":
		dst["reasoning_effort"] = "high"
	}
}
