package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

// 固定账号的 6004 降级只能选该账号真正能跑的候选；第一个候选只有别的
// 账号有，应跳过并继续链上的下一个候选。
func TestDeepPinnedFallbackUsesOwnerAccounts(t *testing.T) {
	resetAt := time.Now().Add(2 * time.Hour)
	resetText, _ := resetStampForTest(t, resetAt)
	var mu sync.Mutex
	var seen []string
	server := func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		var body struct {
			Model string `json:"model"`
		}
		_ = json.Unmarshal(raw, &body)
		mu.Lock()
		seen = append(seen, body.Model)
		mu.Unlock()
		if body.Model == "deepseek-v4.1-flash" {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(429)
			io.WriteString(w, `{"code":6004,"msg":"usage exceeds frequency limit, your usage will reset at `+resetText+` UTC+8"}`)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
	}
	make := func(pinned bool) (int, []string) {
		g, p, _, _ := fallbackTestGateway(t, server)
		p.Accounts[0].Models = []string{"deepseek-v4.1-flash", "hy3"}
		other := p.Accounts[0]
		other.UID = "acct-2"
		other.Models = []string{"deepseek-v4.1-flash", "deepseek-v4.1-flash-sg"}
		p.Accounts = append(p.Accounts, other)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
			"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg", "hy3"},
		}}
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		req := fallbackChatRequest(t)
		if pinned {
			req = req.WithContext(context.WithValue(req.Context(), pinnedAccount{}, "acct-1"))
		}
		mu.Lock()
		seen = nil
		mu.Unlock()
		rec := httptest.NewRecorder()
		g.deepRequest(rec, req, "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		return rec.Code, got
	}

	t.Run("normal-unpinned-takes-sg", func(t *testing.T) {
		code, got := make(false)
		if code != 200 || len(got) < 2 || got[len(got)-1] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("unpinned control: code=%d seen=%v", code, got)
		}
	})
	t.Run("pinned-picks-hy3-via-owner-account", func(t *testing.T) {
		code, got := make(true)
		if code != 200 || len(got) != 2 || got[1] != "hy3" {
			t.Errorf("pinned expected fallback to hy3 via owner account: code=%d seen=%v", code, got)
		}
	})
}

// 降级候选写在账号 Models 里但此刻处于模型冷却时，不能把它当作可用；
// 应继续选择链上的下一个目标。
func TestDeepFallbackSkipsCoolingModel(t *testing.T) {
	resetAt := time.Now().Add(2 * time.Hour)
	resetText, _ := resetStampForTest(t, resetAt)
	var mu sync.Mutex
	var seen []string
	server := func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		var body struct {
			Model string `json:"model"`
		}
		_ = json.Unmarshal(raw, &body)
		mu.Lock()
		seen = append(seen, body.Model)
		mu.Unlock()
		if body.Model == "deepseek-v4.1-flash" {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(429)
			io.WriteString(w, `{"code":6004,"msg":"usage exceeds frequency limit, your usage will reset at `+resetText+` UTC+8"}`)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
	}
	for _, tc := range []struct {
		name    string
		cooling bool
		want    string
	}{
		{name: "control-no-cooling-uses-sg", cooling: false, want: "deepseek-v4.1-flash-sg"},
		{name: "cooling-sg-skips-to-hy3", cooling: true, want: "hy3"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			g, p, _, _ := fallbackTestGateway(t, server)
			p.Accounts[0].Models = []string{"deepseek-v4.1-flash", "deepseek-v4.1-flash-sg", "hy3"}
			p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
				"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg", "hy3"},
			}}
			if !g.deep.install(p) {
				t.Fatal("install failed")
			}
			if tc.cooling {
				g.deep.pool.RetryAfter("acct-1", "deepseek-v4.1-flash-sg", time.Hour)
			}
			mu.Lock()
			seen = nil
			mu.Unlock()
			rec := httptest.NewRecorder()
			g.deepRequest(rec, fallbackChatRequest(t), "chat")
			mu.Lock()
			got := append([]string(nil), seen...)
			mu.Unlock()
			if rec.Code != 200 || len(got) != 2 || got[1] != tc.want {
				t.Errorf("expected fallback target %s: code=%d seen=%v", tc.want, rec.Code, got)
			}
		})
	}
}

// 检测锚点已超过 24 小时时，窗口只统计最近 24 小时，不能从老 reset 累计。
func TestDeepEarlySwitchStaleAnchorUsesLast24h(t *testing.T) {
	var mu sync.Mutex
	var seen []string
	server := func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		var body struct {
			Model string `json:"model"`
		}
		_ = json.Unmarshal(raw, &body)
		mu.Lock()
		seen = append(seen, body.Model)
		mu.Unlock()
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
	}
	g, p, _, _ := fallbackTestGateway(t, server)
	p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
		"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"},
	}}
	p.FreeCapEarlyMarginM = 5
	p.ModelCaps = map[string]map[string]modelCapState{
		"acct-1": {"deepseek-v4.1-flash": {Reset: float64(time.Now().Add(-48 * time.Hour).Unix()), Tokens: 50_000_000}},
	}
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	// 旧窗口（36 小时前）45M + 最近 24 小时内仅 1M。按最近 24 小时不应切。
	commitFallbackUsage(t, g, "old-window", "acct-1", "deepseek-v4.1-flash", float64(time.Now().Add(-36*time.Hour).Unix()), 45_000_000, nil)
	commitFallbackUsage(t, g, "recent", "acct-1", "deepseek-v4.1-flash", float64(time.Now().Add(-1*time.Hour).Unix()), 1_000_000, nil)
	rec := httptest.NewRecorder()
	g.deepRequest(rec, fallbackChatRequest(t), "chat")
	mu.Lock()
	got := append([]string(nil), seen...)
	mu.Unlock()
	if rec.Code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
		t.Errorf("stale anchor should only count last 24h (1M) and stay on flash: code=%d seen=%v", rec.Code, got)
	}
}

// 提前切换先拿的是当前账号的租约。首个全局候选只有别的账号能跑时，应继续
// 看本账号可跑的后续候选，而不是整条放弃。
func TestDeepEarlySwitchSkipsUnavailableFirstTarget(t *testing.T) {
	code, got := runEarlySwitchRequest(t, func(p *deepPolicy) {
		p.Accounts[0].Models = []string{"deepseek-v4.1-flash", "hy3"}
		other := p.Accounts[0]
		other.UID = "acct-2"
		other.Models = []string{"deepseek-v4.1-flash", "deepseek-v4.1-flash-sg"}
		p.Accounts = append(p.Accounts, other)
		p.ModelFallback.Chains = map[string][]string{
			"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg", "hy3"},
		}
	}, 45_000_000)
	if code != 200 || len(got) != 1 || got[0] != "hy3" {
		t.Errorf("early switch should skip sg (only other account) and use owner's hy3: code=%d seen=%v", code, got)
	}
}

// Key 白名单写候选原名，而 intl 别名把落盘后的上游名解析为 -sg 时，候选
// 或 resolved 任一被允许就应可切换；切换后后续准入也要沿用这个口径。
func TestDeepFallbackWhitelistCandidateAlias(t *testing.T) {
	resetAt := time.Now().Add(2 * time.Hour)
	resetText, _ := resetStampForTest(t, resetAt)
	var mu sync.Mutex
	var seen []string
	server := func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		var body struct {
			Model string `json:"model"`
		}
		_ = json.Unmarshal(raw, &body)
		mu.Lock()
		seen = append(seen, body.Model)
		mu.Unlock()
		if body.Model == "hy3" {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(429)
			io.WriteString(w, `{"code":6004,"msg":"usage exceeds frequency limit, your usage will reset at `+resetText+` UTC+8"}`)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
	}
	for _, tc := range []struct {
		name string
		key  []string
	}{
		{name: "candidate-whitelisted", key: []string{"hy3", "deepseek-v4.1-flash"}},
		{name: "resolved-whitelisted-control", key: []string{"hy3", "deepseek-v4.1-flash-sg"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			g, p, _, _ := fallbackTestGateway(t, server)
			p.IntlModels = map[string]string{"deepseek-v4.1-flash": "deepseek-v4.1-flash-sg"}
			p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
				"hy3": {"deepseek-v4.1-flash"},
			}}
			p.Accounts[0].Models = []string{"hy3", "deepseek-v4.1-flash", "deepseek-v4.1-flash-sg"}
			p.Keys[0].Models = tc.key
			if !g.deep.install(p) {
				t.Fatal("install failed")
			}
			req := httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader(
				`{"model":"hy3","messages":[{"role":"user","content":"hi"}],"stream":true}`))
			req.Header.Set("Authorization", "Bearer synthetic")
			mu.Lock()
			seen = nil
			mu.Unlock()
			rec := httptest.NewRecorder()
			g.deepRequest(rec, req, "chat")
			mu.Lock()
			got := append([]string(nil), seen...)
			mu.Unlock()
			if rec.Code != 200 || len(got) != 2 || got[0] != "hy3" || got[1] != "deepseek-v4.1-flash-sg" {
				t.Errorf("candidate-or-resolved whitelist: code=%d seen=%v body=%s", rec.Code, got, rec.Body.String())
			}
		})
	}
}
