package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// newReserveGateway loads a real on-disk policy through readDiskPolicy so the
// regression covers account admission, not just a hand-built CreditGuard.
func newReserveGateway(t *testing.T, credits any, accountExtra map[string]any, handler http.HandlerFunc) (*gateway, *deepPolicy) {
	t.Helper()
	g, base, dir, _ := fallbackTestGateway(t, handler)
	endpoint := base.Accounts[0].URL
	t.Setenv("WB_INTL_MODEL_ALIAS", "0")
	catalog := t.TempDir()
	t.Setenv("WB_PROXY_CATALOG_DIR", catalog)
	saveAuthority(t, filepath.Join(catalog, "product-config-intl.json"), map[string]any{
		"models": []any{
			map[string]any{"id": "deepseek-v4.1-flash", "credits": "x0.00"},
			map[string]any{"id": "deepseek-v4.1-flash-sg", "credits": "x0.11"},
		},
	})
	fields := map[string]any{
		"realm":   "intl",
		"credits": map[string]any{"remain": credits, "used": 0, "size": 100},
	}
	for k, v := range accountExtra {
		fields[k] = v
	}
	diskFixtureAccount(t, dir, "acct-1", fields)
	saveAuthority(t, filepath.Join(dir, "settings.json"), map[string]any{
		"api_keys": []any{map[string]any{"id": "key", "key": "synthetic", "enabled": true, "realm": "intl"}},
		"limits": map[string]any{"reserve_credits": map[string]any{
			"global": 0, "intl": 100,
		}},
		"model_fallback": map[string]any{
			"enabled": true, "auto_chain": false,
			"chains": map[string]any{"deepseek-v4.1-flash": []string{"deepseek-v4.1-flash-sg"}},
		},
		"free_cap_early_margin_m": 5,
		"default_realm":           "intl",
	})
	p, err := readDiskPolicy(dir)
	if err != nil {
		t.Fatalf("readDiskPolicy: %v", err)
	}
	p.Default, p.Limit, p.WaitMS = "intl", 4, 2000
	for i := range p.Accounts {
		p.Accounts[i].URL = endpoint
	}
	// The authority snapshot binds the account URL; recapture after pointing
	// the loaded account at the fake upstream.
	p.local = newAutonomy(dir)
	p.local.capture(p)
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	return g, p
}

func reserveChatRequest(t *testing.T, model string) *http.Request {
	t.Helper()
	body := `{"model":"` + model + `","messages":[{"role":"user","content":"hi"}],"stream":true}`
	req := httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer synthetic")
	return req
}

func TestFreeModelAdmissionBelowReserve(t *testing.T) {
	for _, tc := range []struct {
		name    string
		credits int
	}{
		{"below-reserve-75", 75},
		{"at-reserve-100", 100},
		{"zero-balance", 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var mu sync.Mutex
			var seen []string
			handler := func(w http.ResponseWriter, r *http.Request) {
				var body struct {
					Model string `json:"model"`
				}
				_ = json.NewDecoder(r.Body).Decode(&body)
				mu.Lock()
				seen = append(seen, body.Model)
				mu.Unlock()
				w.Header().Set("Content-Type", "text/event-stream")
				io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
			}
			g, p := newReserveGateway(t, tc.credits, nil, handler)
			if len(p.Accounts) != 1 || p.Accounts[0].Guard == nil {
				t.Fatalf("balance %d account must remain loaded with a guard: %#v", tc.credits, p.Accounts)
			}

			rec := httptest.NewRecorder()
			g.deepRequest(rec, reserveChatRequest(t, "deepseek-v4.1-flash"), "chat")
			if rec.Code != http.StatusOK {
				t.Fatalf("free model with balance %d got %d: %s", tc.credits, rec.Code, rec.Body.String())
			}
			mu.Lock()
			got := append([]string(nil), seen...)
			mu.Unlock()
			if len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
				t.Fatalf("free request with balance %d reached upstream as %#v", tc.credits, got)
			}

			paid := httptest.NewRecorder()
			g.deepRequest(paid, reserveChatRequest(t, "deepseek-v4.1-flash-sg"), "chat")
			if paid.Code != http.StatusServiceUnavailable || !strings.Contains(paid.Body.String(), "no eligible account for requested model") {
				t.Fatalf("paid model with balance %d got %d: %s", tc.credits, paid.Code, paid.Body.String())
			}
			mu.Lock()
			got = append([]string(nil), seen...)
			mu.Unlock()
			if len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
				t.Fatalf("paid request with balance %d reached upstream: %#v", tc.credits, got)
			}
		})
	}
}

func TestEarlySwitchSkipsReserveBlockedPaid(t *testing.T) {
	for _, tc := range []struct {
		name    string
		credits int
		want    string
	}{
		{"below-reserve-stays-free", 75, "deepseek-v4.1-flash"},
		{"above-reserve-still-early-switches", 101, "deepseek-v4.1-flash-sg"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var mu sync.Mutex
			var seen []string
			handler := func(w http.ResponseWriter, r *http.Request) {
				var body struct {
					Model string `json:"model"`
				}
				_ = json.NewDecoder(r.Body).Decode(&body)
				mu.Lock()
				seen = append(seen, body.Model)
				mu.Unlock()
				w.Header().Set("Content-Type", "text/event-stream")
				io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
			}
			reset := float64(time.Now().Add(-time.Hour).Unix())
			g, _ := newReserveGateway(t, tc.credits, map[string]any{
				"modelCaps": map[string]any{
					"deepseek-v4.1-flash": map[string]any{"reset": reset, "tokens": 50_000_000},
				},
			}, handler)
			commitFallbackUsage(t, g, "usage", "acct-1", "deepseek-v4.1-flash", float64(time.Now().Add(-time.Minute).Unix()), 45_000_000, nil)
			rec := httptest.NewRecorder()
			g.deepRequest(rec, reserveChatRequest(t, "deepseek-v4.1-flash"), "chat")
			if rec.Code != http.StatusOK {
				t.Fatalf("balance %d request got %d: %s", tc.credits, rec.Code, rec.Body.String())
			}
			mu.Lock()
			got := append([]string(nil), seen...)
			mu.Unlock()
			if len(got) != 1 || got[0] != tc.want {
				t.Fatalf("balance %d at 45M reached upstream as %#v, want [%s]", tc.credits, got, tc.want)
			}
		})
	}
}

func Test6004ExhaustedFreeDoesNotSpendReserve(t *testing.T) {
	resetText, _ := resetStampForTest(t, time.Now().Add(2*time.Hour))
	var mu sync.Mutex
	var seen []string
	handler := func(w http.ResponseWriter, r *http.Request) {
		var body struct {
			Model string `json:"model"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		mu.Lock()
		seen = append(seen, body.Model)
		mu.Unlock()
		if body.Model == "deepseek-v4.1-flash" {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusTooManyRequests)
			io.WriteString(w, `{"code":6004,"msg":"usage exceeds frequency limit, your usage will reset at `+resetText+` UTC+8"}`)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: "+`{"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`+"\n\ndata: [DONE]\n\n")
	}
	g, _ := newReserveGateway(t, 75, nil, handler)
	rec := httptest.NewRecorder()
	g.deepRequest(rec, reserveChatRequest(t, "deepseek-v4.1-flash"), "chat")
	if rec.Code != http.StatusServiceUnavailable || !strings.Contains(rec.Body.String(), "no eligible account for requested model") {
		t.Fatalf("exhausted free model with no payable account got %d: %s", rec.Code, rec.Body.String())
	}
	mu.Lock()
	got := append([]string(nil), seen...)
	mu.Unlock()
	if len(got) != 1 || got[0] != "deepseek-v4.1-flash" {
		t.Fatalf("exhausted free model tried paid upstream: %#v", got)
	}
}
