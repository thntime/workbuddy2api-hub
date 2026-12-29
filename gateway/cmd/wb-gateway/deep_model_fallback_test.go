package main

import (
	"database/sql"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

func fallbackTestGateway(t *testing.T, handler http.HandlerFunc) (*gateway, *deepPolicy, string, string) {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	dbFile := mediaDB(t)
	g := newGateway(bootstrap{Token: "local", Epoch: "test", Internal: "http://127.0.0.1:1", NativeRoutes: []string{"chat"}})
	t.Cleanup(func() {
		g.transport.CloseIdleConnections()
		g.upstream.CloseIdleConnections()
	})
	g.deep = mediaEngine(t, dbFile, "test")
	g.deep.standalone = true
	dir := t.TempDir()
	diskFixtureAccount(t, dir, "acct-1", map[string]any{"realm": "intl"})
	settings := filepath.Join(dir, "settings.json")
	p := &deepPolicy{Settings: settings, AccountsDir: dir, Default: "intl"}
	p.Limit, p.WaitMS = 4, 2000
	p.Digest = saveAuthority(t, settings, map[string]any{"fixture": "fallback"})
	p.Keys = []dispatch.Key{{ID: "key", Secret: "synthetic", Enabled: true}}
	p.Accounts = []dispatch.Account{{
		UID: "acct-1", Realm: "intl", Enabled: true, URL: server.URL,
		Headers: map[string]string{"Authorization": "Bearer mock"},
		Models:  []string{"deepseek-v4.1-flash", "deepseek-v4.1-flash-sg"},
	}}
	return g, p, dir, dbFile
}

func fallbackChatRequest(t *testing.T) *http.Request {
	t.Helper()
	body := `{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"hi"}],"stream":true}`
	req := httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer synthetic")
	return req
}

func commitFallbackUsage(t *testing.T, g *gateway, id, account, model string, at float64, tokens int64, extra map[string]any) {
	t.Helper()
	row := map[string]any{
		"at": at, "account": account, "realm": "intl", "model": model,
		"outcome": "completed", "status": 200, "key": "key", "total_tokens": tokens,
	}
	for k, v := range extra {
		row[k] = v
	}
	if err := g.deep.store.Begin(id); err != nil {
		t.Fatal(err)
	}
	if err := g.deep.store.Commit(id, row); err != nil {
		t.Fatal(err)
	}
}

func resetStampForTest(t *testing.T, at time.Time) (string, float64) {
	t.Helper()
	stamp := at.In(time.FixedZone("UTC+8", 8*3600)).Truncate(time.Second)
	return stamp.Format("2006-01-02 15:04:05"), float64(stamp.Unix())
}

func runEarlySwitchRequest(t *testing.T, configure func(*deepPolicy), used int64) (int, []string) {
	t.Helper()
	var mu sync.Mutex
	var models []string
	server := func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		var body struct {
			Model string `json:"model"`
		}
		_ = json.Unmarshal(raw, &body)
		mu.Lock()
		models = append(models, body.Model)
		mu.Unlock()
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
	}
	g, p, _, _ := fallbackTestGateway(t, server)
	p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
	p.FreeCapEarlyMarginM = 5
	reset := float64(time.Now().Add(-time.Hour).Unix())
	p.ModelCaps = map[string]map[string]modelCapState{
		"acct-1": {"deepseek-v4.1-flash": {Reset: reset, Tokens: 50_000_000}},
	}
	if configure != nil {
		configure(p)
	}
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	commitFallbackUsage(t, g, "usage", "acct-1", "deepseek-v4.1-flash", float64(time.Now().Add(-time.Minute).Unix()), used, nil)
	rec := httptest.NewRecorder()
	g.deepRequest(rec, fallbackChatRequest(t), "chat")
	mu.Lock()
	got := append([]string(nil), models...)
	mu.Unlock()
	return rec.Code, got
}

func TestDeepModelFallbackConfig(t *testing.T) {
	raw := []byte(`{"api_keys":[],"model_fallback":{"enabled":true,"auto_chain":false,"chains":{"deepseek-v4.1-flash":["deepseek-v4.1-flash-sg","deepseek-v4.1-flash","auto"]}},"free_cap_early_margin_m":5}`)
	var p deepPolicy
	if err := diskSettings(raw, &p); err != nil {
		t.Fatal(err)
	}
	if !p.ModelFallback.Enabled || p.FreeCapEarlyMarginM != 5 {
		t.Fatalf("config not parsed: %+v margin=%d", p.ModelFallback, p.FreeCapEarlyMarginM)
	}
	chain := p.ModelFallback.Chains["deepseek-v4.1-flash"]
	if len(chain) != 1 || chain[0] != "deepseek-v4.1-flash-sg" {
		t.Fatalf("chain not normalized: %#v", chain)
	}
	var q deepPolicy
	if err := diskSettings([]byte(`{"api_keys":[]}`), &q); err != nil {
		t.Fatal(err)
	}
	if q.ModelFallback.Enabled || len(q.ModelFallback.Chains) != 0 || q.FreeCapEarlyMarginM != 0 {
		t.Fatalf("defaults not disabled: %+v margin=%d", q.ModelFallback, q.FreeCapEarlyMarginM)
	}
	// Python 发布的 snapshot 不含这些字段；install 从同一 settings 文件补齐。
	settings := filepath.Join(t.TempDir(), "settings.json")
	if err := os.WriteFile(settings, raw, 0600); err != nil {
		t.Fatal(err)
	}
	hp := &deepPolicy{Settings: settings}
	hydrateQuotaPolicy(hp)
	if !hp.ModelFallback.Enabled || hp.FreeCapEarlyMarginM != 5 || len(hp.ModelFallback.Chains["deepseek-v4.1-flash"]) != 1 {
		t.Fatalf("snapshot policy not hydrated: %+v margin=%d", hp.ModelFallback, hp.FreeCapEarlyMarginM)
	}
}

func TestDeep6004CapPersist(t *testing.T) {
	resetAt := time.Now().Add(2 * time.Hour)
	resetText, wantReset := resetStampForTest(t, resetAt)
	body := `{"code":6004,"msg":"usage exceeds frequency limit, your usage will reset at ` + resetText + ` UTC+8"}`
	server := func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(429)
		io.WriteString(w, body)
	}
	g, p, dir, _ := fallbackTestGateway(t, server)
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	now := float64(time.Now().Unix())
	commitFallbackUsage(t, g, "good", "acct-1", "deepseek-v4.1-flash", now-3600, 10_000_000, nil)
	commitFallbackUsage(t, g, "failed", "acct-1", "deepseek-v4.1-flash", now-1800, 7_000_000, map[string]any{"outcome": "failed", "status": 500})
	commitFallbackUsage(t, g, "missing", "acct-1", "deepseek-v4.1-flash", now-1500, 5_000_000, map[string]any{"usage_missing": true})
	commitFallbackUsage(t, g, "aborted", "acct-1", "deepseek-v4.1-flash", now-1200, 3_000_000, map[string]any{"outcome": "client_aborted", "status": 499})

	rec := httptest.NewRecorder()
	g.deepRequest(rec, fallbackChatRequest(t), "chat")
	if rec.Code != 429 {
		t.Fatalf("expected 429, got %d: %s", rec.Code, rec.Body.String())
	}
	raw, err := os.ReadFile(filepath.Join(dir, "acct-1.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		ModelCaps map[string]struct {
			At     float64 `json:"at"`
			Reset  float64 `json:"reset"`
			Tokens int64   `json:"tokens"`
		} `json:"modelCaps"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	cap := doc.ModelCaps["deepseek-v4.1-flash"]
	if cap.Tokens != 10_000_000 || cap.Reset != wantReset || cap.At <= 0 {
		t.Fatalf("bad persisted cap: %+v (want reset %.0f)", cap, wantReset)
	}
	loaded := loadModelCapsFromDisk(dir, p.Accounts)
	if got := loaded["acct-1"]["deepseek-v4.1-flash"]; got.Tokens != 10_000_000 || got.Reset != wantReset {
		t.Fatalf("cap not reloadable: %+v", got)
	}
}

func TestDeep6004FallbackChain(t *testing.T) {
	resetAt := time.Now().Add(2 * time.Hour)
	resetText, _ := resetStampForTest(t, resetAt)
	var mu sync.Mutex
	var models []string
	server := func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		var body struct {
			Model string `json:"model"`
		}
		_ = json.Unmarshal(raw, &body)
		mu.Lock()
		models = append(models, body.Model)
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
	g, p, _, dbFile := fallbackTestGateway(t, server)
	p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	rec := httptest.NewRecorder()
	g.deepRequest(rec, fallbackChatRequest(t), "chat")
	if rec.Code != 200 {
		t.Fatalf("fallback request got %d: %s", rec.Code, rec.Body.String())
	}
	mu.Lock()
	gotModels := append([]string(nil), models...)
	mu.Unlock()
	if len(gotModels) != 2 || gotModels[0] != "deepseek-v4.1-flash" || gotModels[1] != "deepseek-v4.1-flash-sg" {
		t.Fatalf("models seen: %#v", gotModels)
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

	runCase := func(t *testing.T, code int, configure func(*deepPolicy)) (int, []string) {
		t.Helper()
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
				if code == 6004 {
					io.WriteString(w, `{"code":6004,"msg":"usage exceeds frequency limit, your usage will reset at `+resetText+` UTC+8"}`)
				} else {
					io.WriteString(w, `{"code":9999,"msg":"ordinary throttled"}`)
				}
				return
			}
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
		}
		g, p, _, _ := fallbackTestGateway(t, server)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
		if configure != nil {
			configure(p)
		}
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		return rec.Code, got
	}

	t.Run("no-chain-no-switch", func(t *testing.T) {
		code, got := runCase(t, 6004, func(p *deepPolicy) { p.ModelFallback.Chains = nil })
		if code != 429 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("no chain should not switch: code=%d models=%#v", code, got)
		}
	})
	t.Run("non-6004-429-switches", func(t *testing.T) {
		// v2.9.4 上游新增：ModelFallback 启用时，429 也会按同一降级链换模型。
		code, got := runCase(t, 9999, nil)
		if code != 200 || len(got) != 2 || got[0] != "deepseek-v4.1-flash" || got[1] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("ordinary 429 should switch to fallback model: code=%d models=%#v", code, got)
		}
	})
	t.Run("key-whitelist", func(t *testing.T) {
		code, got := runCase(t, 6004, func(p *deepPolicy) { p.Keys[0].Models = []string{"deepseek-v4.1-flash"} })
		if code != 429 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("key model restriction should block fallback: code=%d models=%#v", code, got)
		}
	})
	t.Run("already-cooling-pool", func(t *testing.T) {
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
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		g.deep.pool.RetryAfter("acct-1", "deepseek-v4.1-flash", time.Hour)
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		if rec.Code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("cooling pool did not fall back: code=%d models=%#v", rec.Code, got)
		}
	})
	t.Run("retry-then-pool-cooling-fallback", func(t *testing.T) {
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
		g, p, _, _ := fallbackTestGateway(t, server)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
		other := p.Accounts[0]
		other.UID = "acct-2"
		p.Accounts = append(p.Accounts, other)
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		g.deep.pool.RetryAfter("acct-2", "deepseek-v4.1-flash", time.Hour)
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		if rec.Code != 200 || len(got) != 2 || got[0] != "deepseek-v4.1-flash" || got[1] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("retry exhausted pool did not fall back: code=%d models=%#v", rec.Code, got)
		}
	})
	t.Run("retry-then-capacity-timeout-fallback", func(t *testing.T) {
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
		g, p, _, _ := fallbackTestGateway(t, server)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
		p.WaitMS = 0
		other := p.Accounts[0]
		other.UID = "acct-2"
		p.Accounts = append(p.Accounts, other)
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		g.deep.pool.RetryAfter("acct-2", "deepseek-v4.1-flash", time.Hour)
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), seen...)
		mu.Unlock()
		if rec.Code != 200 || len(got) != 2 || got[0] != "deepseek-v4.1-flash" || got[1] != "deepseek-v4.1-flash-sg" {
			t.Fatalf("capacity timeout did not fall back: code=%d models=%#v", rec.Code, got)
		}
	})
}

func TestDeepEarlySwitchMargin(t *testing.T) {
	for _, tc := range []struct {
		name string
		used int64
		want string
	}{
		{"below", 44_900_000, "deepseek-v4.1-flash"},
		{"at-threshold", 45_000_000, "deepseek-v4.1-flash-sg"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var mu sync.Mutex
			var models []string
			server := func(w http.ResponseWriter, r *http.Request) {
				raw, _ := io.ReadAll(r.Body)
				var body struct {
					Model string `json:"model"`
				}
				_ = json.Unmarshal(raw, &body)
				mu.Lock()
				models = append(models, body.Model)
				mu.Unlock()
				w.Header().Set("Content-Type", "text/event-stream")
				io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
			}
			g, p, _, _ := fallbackTestGateway(t, server)
			p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
			p.FreeCapEarlyMarginM = 5
			reset := float64(time.Now().Add(-time.Hour).Unix())
			p.ModelCaps = map[string]map[string]modelCapState{
				"acct-1": {"deepseek-v4.1-flash": {Reset: reset, Tokens: 50_000_000}},
			}
			if !g.deep.install(p) {
				t.Fatal("install failed")
			}
			commitFallbackUsage(t, g, "usage", "acct-1", "deepseek-v4.1-flash", float64(time.Now().Add(-time.Minute).Unix()), tc.used, nil)
			rec := httptest.NewRecorder()
			g.deepRequest(rec, fallbackChatRequest(t), "chat")
			if rec.Code != 200 {
				t.Fatalf("early-switch request got %d: %s", rec.Code, rec.Body.String())
			}
			mu.Lock()
			gotModels := append([]string(nil), models...)
			mu.Unlock()
			if len(gotModels) != 1 || gotModels[0] != tc.want {
				t.Fatalf("models seen: %#v, want %s", gotModels, tc.want)
			}
		})
	}

	t.Run("other-account-cap-does-not-leak", func(t *testing.T) {
		var mu sync.Mutex
		var models []string
		server := func(w http.ResponseWriter, r *http.Request) {
			raw, _ := io.ReadAll(r.Body)
			var body struct {
				Model string `json:"model"`
			}
			_ = json.Unmarshal(raw, &body)
			mu.Lock()
			models = append(models, body.Model)
			mu.Unlock()
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
		}
		g, p, _, _ := fallbackTestGateway(t, server)
		p.ModelFallback = modelFallbackPolicy{Enabled: true, Chains: map[string][]string{"deepseek-v4.1-flash": {"deepseek-v4.1-flash-sg"}}}
		p.FreeCapEarlyMarginM = 5
		reset := float64(time.Now().Add(-time.Hour).Unix())
		p.ModelCaps = map[string]map[string]modelCapState{
			"another-account": {"deepseek-v4.1-flash": {Reset: reset, Tokens: 50_000_000}},
		}
		if !g.deep.install(p) {
			t.Fatal("install failed")
		}
		commitFallbackUsage(t, g, "usage", "acct-1", "deepseek-v4.1-flash", float64(time.Now().Add(-time.Minute).Unix()), 45_000_000, nil)
		rec := httptest.NewRecorder()
		g.deepRequest(rec, fallbackChatRequest(t), "chat")
		mu.Lock()
		got := append([]string(nil), models...)
		mu.Unlock()
		if rec.Code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("another account's cap leaked: code=%d models=%#v", rec.Code, got)
		}
	})
	t.Run("margin-zero-no-switch", func(t *testing.T) {
		code, got := runEarlySwitchRequest(t, func(p *deepPolicy) { p.FreeCapEarlyMarginM = 0 }, 45_000_000)
		if code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("margin 0 switched: code=%d models=%#v", code, got)
		}
	})
	t.Run("no-cap-no-switch", func(t *testing.T) {
		code, got := runEarlySwitchRequest(t, func(p *deepPolicy) { p.ModelCaps = nil }, 45_000_000)
		if code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("missing cap switched: code=%d models=%#v", code, got)
		}
	})
	t.Run("nonpositive-threshold-no-switch", func(t *testing.T) {
		code, got := runEarlySwitchRequest(t, func(p *deepPolicy) { p.FreeCapEarlyMarginM = 60 }, 45_000_000)
		if code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("nonpositive threshold switched: code=%d models=%#v", code, got)
		}
	})
	t.Run("no-chain-no-switch", func(t *testing.T) {
		code, got := runEarlySwitchRequest(t, func(p *deepPolicy) { p.ModelFallback.Chains = nil }, 45_000_000)
		if code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("no chain switched: code=%d models=%#v", code, got)
		}
	})
	t.Run("other-model-cap-does-not-leak", func(t *testing.T) {
		code, got := runEarlySwitchRequest(t, func(p *deepPolicy) {
			p.ModelCaps = map[string]map[string]modelCapState{
				"acct-1": {"deepseek-v4.1-flash-sg": {Reset: float64(time.Now().Add(-time.Hour).Unix()), Tokens: 50_000_000}},
			}
		}, 45_000_000)
		if code != 200 || len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
			t.Fatalf("another model's cap leaked: code=%d models=%#v", code, got)
		}
	})
}
