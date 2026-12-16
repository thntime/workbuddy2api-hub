package main

import (
	"context"
	"database/sql"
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

// 一个 6004 样本只能用于紧接其 reset 的 24h 窗口。过期后旧 Tokens 不能继续
// 驱动早切；下一次真实 6004 会按当时的成功用量写入新样本。
func TestDeepEarlySwitchCapExpiresAndRelearns(t *testing.T) {
	now := time.Now()
	cap50Valid := modelCapState{Reset: float64(now.Add(-time.Hour).Unix()), Tokens: 50_000_000}
	cap50JustInside := modelCapState{Reset: float64(now.Add(-24*time.Hour + time.Minute).Unix()), Tokens: 50_000_000}
	cap50AtBoundary := modelCapState{Reset: float64(now.Add(-24 * time.Hour).Unix()), Tokens: 50_000_000}
	cap50Expired := modelCapState{Reset: float64(now.Add(-30 * time.Hour).Unix()), Tokens: 50_000_000}
	cap40Next := modelCapState{Reset: float64(now.Add(-time.Hour).Unix()), Tokens: 40_000_000}
	cap60Next := modelCapState{Reset: float64(now.Add(-time.Hour).Unix()), Tokens: 60_000_000}

	runCase := func(t *testing.T, cap modelCapState, used int64, margin int, want string) {
		t.Helper()
		code, seen := runEarlySwitchRequest(t, func(p *deepPolicy) {
			p.ModelCaps = map[string]map[string]modelCapState{
				"acct-1": {"deepseek-v4.1-flash": cap},
			}
			p.FreeCapEarlyMarginM = margin
		}, used)
		if code != 200 || len(seen) != 1 || seen[0] != want {
			t.Errorf("cap=%+v used=%d margin=%d: code=%d seen=%v want=%s", cap, used, margin, code, seen, want)
		}
	}

	for _, tc := range []struct {
		name   string
		cap    modelCapState
		used   int64
		margin int
		want   string
	}{
		{"valid-first-window-switches", cap50Valid, 45_000_000, 5, "deepseek-v4.1-flash-sg"},
		{"valid-below-threshold-stays", cap50Valid, 44_900_000, 5, "deepseek-v4.1-flash"},
		{"valid-just-inside-first-window", cap50JustInside, 45_000_000, 5, "deepseek-v4.1-flash-sg"},
		{"expired-at-exact-24h-boundary", cap50AtBoundary, 45_000_000, 5, "deepseek-v4.1-flash"},
		{"margin-zero-unchanged", cap50Valid, 45_000_000, 0, "deepseek-v4.1-flash"},
		{"expired-old-sample-does-not-switch", cap50Expired, 45_000_000, 5, "deepseek-v4.1-flash"},
		{"expired-high-used-does-not-guess", cap50Expired, 49_999_999, 5, "deepseek-v4.1-flash"},
		{"relearned-higher-cap-55m-switches", cap60Next, 55_000_000, 5, "deepseek-v4.1-flash-sg"},
		{"relearned-higher-cap-54.9m-stays", cap60Next, 54_900_000, 5, "deepseek-v4.1-flash"},
		{"relearned-lower-cap-35m-switches", cap40Next, 35_000_000, 5, "deepseek-v4.1-flash-sg"},
		{"relearned-lower-cap-34.9m-stays", cap40Next, 34_900_000, 5, "deepseek-v4.1-flash"},
	} {
		t.Run(tc.name, func(t *testing.T) { runCase(t, tc.cap, tc.used, tc.margin, tc.want) })
	}

	// 新真实 6004：过期样本先用 60M 撞线，再验证样本被更新。
	t.Run("expired-real-6004-relearns-higher-cap", func(t *testing.T) {
		resetAt := time.Now().Add(2 * time.Hour)
		resetText, wantReset := resetStampForTest(t, resetAt)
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
		g, p, dir, _ := fallbackTestGateway(t, server)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
			"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"},
		}}
		p.FreeCapEarlyMarginM = 5
		p.ModelCaps = map[string]map[string]modelCapState{
			"acct-1": {"deepseek-v4.1-flash": cap50Expired},
		}
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		commitFallbackUsage(t, g, "cap-expired-used", "acct-1", "deepseek-v4.1-flash",
			float64(time.Now().Add(-time.Minute).Unix()), 60_000_000, nil)
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		if rec.Code != 200 || len(got) != 2 || got[0] != "deepseek-v4.1-flash" || got[1] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("expired sample should let real 6004 relearn then fall back: code=%d seen=%v body=%s", rec.Code, got, rec.Body.String())
		}
		loaded := loadModelCapsFromDisk(dir, p.Accounts)
		if gotCap := loaded["acct-1"]["deepseek-v4.1-flash"]; gotCap.Tokens != 60_000_000 || gotCap.Reset != wantReset {
			t.Fatalf("relearned cap=%+v, want tokens=60000000 reset=%.0f", gotCap, wantReset)
		}
	})

	// 上限下降：旧 50M 样本还没到余量阈值，真实 6004 应立刻把样本改为 40M。
	t.Run("real-6004-at-lower-cap-updates-sample", func(t *testing.T) {
		resetAt := time.Now().Add(2 * time.Hour)
		resetText, wantReset := resetStampForTest(t, resetAt)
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
		g, p, dir, _ := fallbackTestGateway(t, server)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
			"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"},
		}}
		p.FreeCapEarlyMarginM = 5
		p.ModelCaps = map[string]map[string]modelCapState{
			"acct-1": {"deepseek-v4.1-flash": cap50Valid},
		}
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		commitFallbackUsage(t, g, "cap-lowered-used", "acct-1", "deepseek-v4.1-flash",
			float64(time.Now().Add(-time.Minute).Unix()), 40_000_000, nil)
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		if rec.Code != 200 || len(got) != 2 || got[0] != "deepseek-v4.1-flash" || got[1] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("lower real cap should hit 6004 then fall back: code=%d seen=%v body=%s", rec.Code, got, rec.Body.String())
		}
		loaded := loadModelCapsFromDisk(dir, p.Accounts)
		if gotCap := loaded["acct-1"]["deepseek-v4.1-flash"]; gotCap.Tokens != 40_000_000 || gotCap.Reset != wantReset {
			t.Fatalf("lowered cap not learned: got %+v want tokens=40000000 reset=%.0f", gotCap, wantReset)
		}
	})
}

// 国际版四号把免费 flash 额度撞光后，Python 快照里没有账号再声明可服务
// flash（只剩可用的 flash-sg）。初始准入不能直接 503：已有手工降级链要生效。
func TestDeepInitialNoEligibleFallsBackToConfiguredChain(t *testing.T) {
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
	g, p, _, dbFile := fallbackTestGateway(t, server)
	p.Accounts[0].Models = []string{"deepseek-v4.1-flash-sg"}
	p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{
		"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"},
	}}
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	rec := httptest.NewRecorder()
	g.deepRequest(rec, fallbackChatRequest(t), "chat")
	mu.Lock()
	got := append([]string(nil), seen...)
	mu.Unlock()
	if rec.Code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash-sg" {
		t.Fatalf("initial no eligible should fall back: code=%d seen=%v body=%s", rec.Code, got, rec.Body.String())
	}
	db, err := sql.Open("sqlite", dbFile)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var model, requested, fallback string
	if err = db.QueryRow(`SELECT model,
		coalesce(json_extract(CAST(raw AS TEXT),'$.requested_model'),''),
		coalesce(json_extract(CAST(raw AS TEXT),'$.fallback_from'),'')
		FROM events ORDER BY id DESC LIMIT 1`).Scan(&model, &requested, &fallback); err != nil {
		t.Fatal(err)
	}
	if model != "deepseek-v4.1-flash-sg" || requested != "deepseek-v4.1-flash" || fallback != "deepseek-v4.1-flash" {
		t.Fatalf("usage attribution: model=%q requested=%q fallback=%q", model, requested, fallback)
	}
}
