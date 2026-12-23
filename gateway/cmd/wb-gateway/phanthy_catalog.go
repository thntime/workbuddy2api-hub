package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

// Phanthy 的静态兜底目录与 backend/wb_phanthy.py 的 MODEL_SPECS 一致。
// 正常路径应优先使用 Python 写入 accounts/phanthy/catalog.json 的真实目录。
type phanthyModelSpec struct {
	ID               string   `json:"id"`
	Name             string   `json:"name"`
	ContextWindow    int      `json:"contextWindow"`
	MaxTokens        int      `json:"maxTokens"`
	Input            []string `json:"input"`
	ReasoningEfforts []string `json:"reasoningEfforts"`
	Rate             *float64 `json:"rate,omitempty"`
}

var phanthySeedModelSpecs = []phanthyModelSpec{
	{ID: "Phanthy-fast", Name: "Phanthy Fast", ContextWindow: 128000, MaxTokens: 16000, Input: []string{"text"}, ReasoningEfforts: []string{}},
	{ID: "Phanthy-pro", Name: "Phanthy Pro", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "Phanthy-ultra", Name: "Phanthy Ultra", ContextWindow: 1000000, MaxTokens: 64000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "deepseek-v4.1-flash-1017", Name: "DeepSeek V4.1 Flash", ContextWindow: 128000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "glm-5.2", Name: "GLM 5.2", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "glm-5.3", Name: "GLM 5.3", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "glm-5.3-flash", Name: "GLM 5.3 Flash", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "kimi-k2.7-code", Name: "Kimi K2.7 Code", ContextWindow: 256000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "kimi-k3", Name: "Kimi K3", ContextWindow: 256000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{"low", "high"}},
	{ID: "Phana-5.2f", Name: "Phana 5.2f", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{}},
	{ID: "Phana-5.5o", Name: "Phana 5.5o", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{}},
	{ID: "Phana-5.5s", Name: "Phana 5.5s", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{}},
	{ID: "Phano-6.1s", Name: "Phano 6.1s", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{}},
	{ID: "Phano-6a", Name: "Phano 6a", ContextWindow: 200000, MaxTokens: 32000, Input: []string{"text"}, ReasoningEfforts: []string{}},
}

func phanthyReadCatalog(accountsDir string) ([]phanthyModelSpec, float64, bool) {
	if strings.TrimSpace(accountsDir) == "" {
		return nil, 0, false
	}
	path := filepath.Join(accountsDir, "phanthy", "catalog.json")
	raw, ok := localRead(path)
	if !ok || len(raw) == 0 || len(raw) > 4<<20 {
		return nil, 0, false
	}
	var doc struct {
		Specs     []phanthyModelSpec `json:"specs"`
		FetchedAt float64            `json:"fetched_at"`
	}
	if json.Unmarshal(raw, &doc) != nil || len(doc.Specs) == 0 {
		return nil, 0, false
	}
	seen := make(map[string]bool, len(doc.Specs))
	out := make([]phanthyModelSpec, 0, len(doc.Specs))
	for _, spec := range doc.Specs {
		spec.ID = strings.TrimSpace(spec.ID)
		key := strings.ToLower(spec.ID)
		if spec.ID == "" || seen[key] || len(spec.ID) > 200 {
			continue
		}
		seen[key] = true
		if spec.Name == "" {
			spec.Name = spec.ID
		}
		if len(spec.Input) == 0 {
			spec.Input = []string{"text"}
		}
		if spec.ContextWindow < 0 || spec.MaxTokens < 0 {
			continue
		}
		out = append(out, spec)
	}
	if len(out) == 0 {
		return nil, 0, false
	}
	fetched := doc.FetchedAt
	if fetched == 0 {
		if info, err := os.Stat(path); err == nil {
			fetched = float64(info.ModTime().Unix())
		} else {
			fetched = float64(time.Now().Unix())
		}
	}
	return out, fetched, true
}

func phanthyModelSpecs(accountsDir string) []phanthyModelSpec {
	if specs, _, ok := phanthyReadCatalog(accountsDir); ok {
		return specs
	}
	return append([]phanthyModelSpec(nil), phanthySeedModelSpecs...)
}

func phanthyModelIDs(accountsDir string) []string {
	specs := phanthyModelSpecs(accountsDir)
	out := make([]string, 0, len(specs))
	for _, spec := range specs {
		out = append(out, spec.ID)
	}
	return out
}

func phanthyModelSpecFor(accountsDir, model string) (phanthyModelSpec, bool) {
	low := strings.ToLower(strings.TrimSpace(model))
	for _, spec := range phanthyModelSpecs(accountsDir) {
		if strings.ToLower(spec.ID) == low {
			return spec, true
		}
	}
	return phanthyModelSpec{}, false
}

func phanthyCatalogMetadata(accountsDir string) (map[string]map[string]any, map[string]any) {
	specs, fetched, remote := phanthyReadCatalog(accountsDir)
	if !remote {
		specs = append([]phanthyModelSpec(nil), phanthySeedModelSpecs...)
		fetched = float64(time.Now().Unix())
	}
	meta := make(map[string]map[string]any, len(specs))
	for _, spec := range specs {
		efforts := append([]string(nil), spec.ReasoningEfforts...)
		row := map[string]any{
			"name":              spec.Name,
			"maxInputTokens":    spec.ContextWindow,
			"maxOutputTokens":   spec.MaxTokens,
			"supportsImages":    slices.Contains(spec.Input, "image"),
			"supportsToolCall":  true,
			"supportsReasoning": len(efforts) > 0,
			"ownedBy":           "phanthy",
			"provider":          "phanthy",
			"phanthy":           true,
		}
		if len(efforts) > 0 {
			row["reasoning"] = map[string]any{
				"supportedEfforts":   efforts,
				"canDisableThinking": slices.Contains(efforts, "off"),
			}
		}
		if spec.Rate != nil {
			row["rate"] = *spec.Rate
		}
		meta[strings.ToLower(spec.ID)] = row
	}
	sourceName := "static"
	if remote {
		sourceName = "remote"
	}
	return meta, map[string]any{"source": sourceName, "fetched_at": fetched, "stale": false}
}
