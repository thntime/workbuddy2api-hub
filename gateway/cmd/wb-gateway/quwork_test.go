package main

import (
	"database/sql"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

func TestQuWorkRealmSettings(t *testing.T) {
	diskSettingsEnv(t)
	raw := `{"api_keys":[{"id":"qw","name":"new-api-quwork","key":"fixture","enabled":true,"realm":"quwork","account_mode":"rotation","rotation_accounts":["17425"]}],
	"default_realm":"quwork","realm_priority":["quwork","intl"],"realm_fallback_enabled":true,"realm_fallback_chain":"quwork>intl",
	"unified_models_enabled":true,"unified_models":{"deepseek-v4.1-flash":{"cn":"deepseek-v4.1-flash","quwork":"deepseek-flash"}}}`
	var p deepPolicy
	if err := diskSettings([]byte(raw), &p); err != nil {
		t.Fatal(err)
	}
	if p.Default != "quwork" || len(p.Keys) != 1 || p.Keys[0].Realm != "quwork" ||
		p.Keys[0].AccountMode != "rotation" || !slices.Equal(p.Keys[0].RotationAccounts, []string{"17425"}) ||
		!p.Keys[0].AllowsAccount("17425") || !localSettings([]byte(raw), p.Keys) {
		t.Fatal("quwork key/default routing not accepted")
	}
	if got := p.UnifiedModels["deepseek-v4.1-flash"]["quwork"]; got != "deepseek-flash" {
		t.Fatalf("quwork unified target lost: %q", got)
	}
	if got := routeModel(&p, "deepseek-v4.1-flash", "quwork"); got != "deepseek-flash" {
		t.Fatalf("quwork unified route = %q", got)
	}
	if !slices.Contains(p.fallbacks()["quwork"], "intl") {
		t.Fatal("quwork fallback edge lost")
	}
}

func TestDiskProvidersQuWork(t *testing.T) {
	dir, cfg := diskProviderFixture(t)
	t.Setenv("WB_QUWORK_LLM_BASE", "http://127.0.0.1:1/quwork/")
	if err := os.Mkdir(filepath.Join(dir, "quwork"), 0700); err != nil {
		t.Fatal(err)
	}
	authPath := filepath.Join(dir, "quwork", "quwork-17425.json")
	statePath := filepath.Join(dir, "quwork", "state.json")
	auth := map[string]any{"uid": "17425", "access_token": "fixture-web-access",
		"llm_token": "sk-fixture-llm", "expires_at": time.Now().Add(time.Hour).UnixMilli()}
	saveAuthority(t, authPath, auth)
	saveAuthority(t, statePath, map[string]any{"accounts": map[string]any{"17425": map[string]any{"weight": 1, "disabled_models": []string{}}}})
	cfg["quwork"] = map[string]any{"enabled": true, "max_concurrent": 2}
	before, err := diskRevision(dir)
	if err != nil {
		t.Fatal(err)
	}
	p, rows := diskProviderPolicy(t, dir, cfg)
	qw, ok := rows["17425"]
	if !ok {
		t.Fatal("QuWork account missing from authoritative policy")
	}
	if qw.URL != "http://127.0.0.1:1/quwork/v1/chat/completions" ||
		qw.Headers["Authorization"] != "Bearer sk-fixture-llm" ||
		!strings.Contains(qw.Headers["User-Agent"], "Mozilla/5.0") ||
		qw.Headers["X-QuWork-Chat-Env"] != "prod" || qw.Headers["X-QuWork-Chat-Version"] != "1.0" ||
		!slices.Equal(qw.Models, quworkModelIDs()) || qw.MaxConcurrent != 2 || qw.Expires != 0 {
		t.Fatalf("QuWork account mismatch: %+v", qw)
	}
	if !p.local.current(p) || len(p.local.filter(p, p.Config).Accounts) != len(rows) {
		t.Fatal("QuWork authority not live")
	}
	saveAuthority(t, statePath, map[string]any{"accounts": map[string]any{"17425": map[string]any{
		"disabled_models": []string{"deepseek-flash"},
	}}})
	_, rows = diskProviderPolicy(t, dir, cfg)
	if slices.Contains(rows["17425"].Models, "deepseek-flash") {
		t.Fatal("disabled QuWork model republished")
	}
	saveAuthority(t, statePath, map[string]any{"accounts": map[string]any{"17425": map[string]any{"manual_disabled": true}}})
	_, rows = diskProviderPolicy(t, dir, cfg)
	if _, ok := rows["17425"]; ok {
		t.Fatal("manually disabled QuWork account republished")
	}
	saveAuthority(t, statePath, map[string]any{"accounts": map[string]any{"17425": map[string]any{}}})
	auth["llm_token"] = "sk-fixture-rotated"
	saveAuthority(t, authPath, auth)
	after, err := diskRevision(dir)
	if err != nil {
		t.Fatal(err)
	}
	if after == before {
		t.Fatal("QuWork credential revision not observed")
	}
	_, rows = diskProviderPolicy(t, dir, cfg)
	if got := rows["17425"].Headers["Authorization"]; got != "Bearer sk-fixture-rotated" {
		t.Fatalf("rotated QuWork token not published: %q", got)
	}
}

func TestDeepProviderQuWorkProtocols(t *testing.T) {
	for _, tc := range []struct{ route, input, jsonMarker, terminal string }{
		{"chat", providerChatFixture, `"content":"hello"`, "data: [DONE]"},
		{"responses", `{"instructions":"sys","input":[{"role":"user","content":[{"type":"input_text","text":"hi"}]}],"max_output_tokens":30}`, `"output_text":"hello"`, "event: response.completed"},
		{"messages", `{"system":[{"type":"text","text":"sys"}],"messages":[{"role":"user","content":"hi"}],"max_tokens":30}`, `"text":"hello"`, "event: message_stop"},
	} {
		for _, stream := range []bool{false, true} {
			name := tc.route + "/json"
			if stream {
				name = tc.route + "/stream"
			}
			t.Run(name, func(t *testing.T) {
				g, a := providerFixture(t, "quwork", func(w http.ResponseWriter, r *http.Request) {
					if r.Header.Get("Authorization") != "Bearer sk-fixture-quwork" ||
						!strings.Contains(r.Header.Get("User-Agent"), "Mozilla/5.0") ||
						r.Header.Get("X-QuWork-Chat-Env") != "prod" ||
						r.Header.Get("X-QuWork-Chat-Version") != "1.0" ||
						r.Header.Get("x-quwork-chat-t") == "" || r.Header.Get("x-quwork-chat-v") != "1.0" {
						t.Error("QuWork headers mismatch")
					}
					var in providerObject
					if json.NewDecoder(r.Body).Decode(&in) != nil {
						t.Error("bad body")
						return
					}
					if in["stream"] != true || chatMap(in["stream_options"])["include_usage"] != true {
						t.Error("stream contract mismatch")
					}
					msgs := chatList(in["messages"])
					if len(msgs) == 0 || chatMap(msgs[len(msgs)-1])["content"] != "hi" {
						t.Error("user message missing")
					}
					if tc.route != "chat" && (len(msgs) != 2 || chatMap(msgs[0])["content"] != "sys" || in["max_tokens"] != float64(30)) {
						t.Errorf("system or max_tokens mismatch: %#v", in)
					}
					w.Header().Set("Content-Type", "text/event-stream")
					io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"hello\"},\"finish_reason\":null}]}\r\n\r\n"+
						"data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\n"+
						"data: {\"choices\":[],\"usage\":{\"prompt_tokens\":11,\"completion_tokens\":7,\"total_tokens\":18,\"prompt_tokens_details\":{\"cached_tokens\":4},\"completion_tokens_details\":{\"reasoning_tokens\":2}}}\n\ndata: [DONE]\n\n")
				})
				a.Headers = map[string]string{
					"Authorization":         "Bearer sk-fixture-quwork",
					"User-Agent":            defaultQuWorkUserAgent,
					"X-QuWork-Chat-Env":     "prod",
					"X-QuWork-Chat-Version": "1.0",
				}
				body := providerInput(t, tc.input)
				body["stream"] = stream
				w := httptest.NewRecorder()
				usage, status, err := g.deepProvider(w, httptest.NewRequest("POST", "/", nil), a, tc.route, body, "deepseek-flash")
				if err != nil || status != 200 || usage["total_tokens"] != float64(18) || usage["cached_tokens"] != float64(4) {
					t.Fatalf("%d %v %v", status, err, usage)
				}
				got := w.Body.String()
				if !strings.Contains(got, "hello") {
					t.Fatal(got)
				}
				if stream {
					if !w.Flushed || strings.Count(got, tc.terminal) != 1 {
						t.Fatal(got)
					}
				} else if !json.Valid(w.Body.Bytes()) || !strings.Contains(got, tc.jsonMarker) {
					t.Fatal(got)
				}
			})
		}
	}
}

func TestQuWorkThinkingMapping(t *testing.T) {
	cases := []struct {
		name, model, raw, wantType, wantEffort string
	}{
		{"deepseek-off", "deepseek-flash", `{"messages":[{"role":"user","content":"hi"}],"reasoning_effort":"off"}`, "disabled", ""},
		{"deepseek-high", "deepseek-flash", `{"messages":[{"role":"user","content":"hi"}],"reasoning_effort":"high"}`, "enabled", "high"},
		{"deepseek-xhigh", "deepseek-flash", `{"messages":[{"role":"user","content":"hi"}],"reasoning_effort":"xhigh"}`, "enabled", "high"},
		{"glm-high", "glm-5.3-flash", `{"messages":[{"role":"user","content":"hi"}],"reasoning_effort":"high"}`, "enabled", ""},
		{"qwen-low", "qwen3.8-flash", `{"messages":[{"role":"user","content":"hi"}],"reasoning_effort":"low"}`, "enabled", "low"},
		{"kimi-high", "kimi-k3", `{"messages":[{"role":"user","content":"hi"}],"reasoning_effort":"high"}`, "", ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			body := providerInput(t, tc.raw)
			dst, err := providerChatBody("quwork", "chat", tc.model, body)
			if err != nil {
				t.Fatal(err)
			}
			gotType := chatString(chatMap(dst["thinking"])["type"])
			gotEffort := chatString(dst["reasoning_effort"])
			if gotType != tc.wantType || gotEffort != tc.wantEffort {
				t.Fatalf("thinking=%q effort=%q, want %q/%q: %#v", gotType, gotEffort, tc.wantType, tc.wantEffort, dst)
			}
			if dst["stream"] != true || chatMap(dst["stream_options"])["include_usage"] != true {
				t.Fatal("missing stream/usage defaults")
			}
		})
	}
}

func TestQuWorkCatalogMetadata(t *testing.T) {
	meta, source := readCatalogMetadata(t.TempDir(), "quwork")
	if len(meta) != 12 || source["source"] != "quwork" {
		t.Fatalf("metadata count=%d source=%v", len(meta), source)
	}
	ds := catalogModelEntry("deepseek-flash", meta["deepseek-flash"], "quwork")
	if ds["name"] != "DeepSeek-V4.1-Flash" || ds["owned_by"] != "quwork" || ds["context_length"] != 1000000 ||
		ds["max_output_tokens"] != 384000 || ds["supports_vision"] != true || ds["supports_reasoning"] != true {
		t.Fatalf("deepseek-flash metadata: %#v", ds)
	}
	if !slices.Equal(catalogStrings(ds["reasoning_efforts"]), []string{"off", "low", "high", "max"}) {
		t.Fatalf("reasoning efforts: %#v", ds["reasoning_efforts"])
	}
	glm := catalogModelEntry("glm-5.3-flash", meta["glm-5.3-flash"], "quwork")
	if glm["supports_vision"] != true {
		t.Fatal("QuWork glm-5.3-flash vision wrongly cleared")
	}
	mm := catalogModelEntry("MiniMax-M2.5", meta["minimax-m2.5"], "quwork")
	if mm["name"] != "MiniMax-M2.5" || mm["supports_reasoning"] != false || mm["reasoning_efforts"] != nil {
		t.Fatalf("MiniMax metadata: %#v", mm)
	}
}

func TestQuWorkCatalogVisibility(t *testing.T) {
	p := &deepPolicy{}
	p.Keys = []dispatch.Key{{ID: "qw", Enabled: true, Secret: "qw-secret", Realm: "quwork"}}
	p.Accounts = []dispatch.Account{{UID: "17425", Realm: "quwork", Enabled: true, Models: quworkModelIDs()}}
	p.UnifiedModelsEnabled = true
	p.UnifiedModels = map[string]map[string]string{"deepseek-v4.1-flash": {"quwork": "deepseek-flash"}}
	d := &deepEngine{}
	d.policy.Store(p)
	r := httptest.NewRequest("GET", "http://example.org/v1/models", nil)
	r.Header.Set("Authorization", "Bearer qw-secret")
	w := httptest.NewRecorder()
	d.catalog(w, r)
	if w.Code != 200 {
		t.Fatalf("catalog status %d: %s", w.Code, w.Body.String())
	}
	var got struct {
		Realm string
		Data  []map[string]any
	}
	if err := json.Unmarshal(w.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if got.Realm != "quwork" || len(got.Data) != 13 {
		t.Fatalf("realm=%q entries=%d", got.Realm, len(got.Data))
	}
	byID := map[string]map[string]any{}
	for _, row := range got.Data {
		byID[row["id"].(string)] = row
	}
	if ds := byID["deepseek-flash"]; ds == nil || ds["supports_vision"] != true || ds["reasoning_efforts"] == nil || ds["owned_by"] != "quwork" {
		t.Fatalf("deepseek-flash entry missing metadata: %#v", ds)
	}
	if byID["deepseek-v4.1-flash"] == nil {
		t.Fatal("QuWork unified alias not advertised in catalog")
	}
}

func TestProviderRequestEffort(t *testing.T) {
	for _, tc := range []struct {
		name, route, body, want string
	}{
		{"chat-high", "chat", `{"reasoning_effort":"high"}`, "high"},
		{"chat-off", "chat", `{"reasoning_effort":"off"}`, "none"},
		{"chat-reasoning-string", "chat", `{"reasoning":"max"}`, "max"},
		{"responses-reasoning", "responses", `{"reasoning":{"effort":"low"}}`, "low"},
		{"messages-effort", "messages", `{"effort":"high"}`, "high"},
		{"thinking-disabled", "chat", `{"thinking":{"type":"disabled"}}`, "none"},
		{"absent", "chat", `{"messages":[]}`, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			body := providerInput(t, tc.body)
			if got := providerRequestEffort(tc.route, body); got != tc.want {
				t.Fatalf("effort=%q want %q", got, tc.want)
			}
		})
	}
}

func TestProviderMessagesEffortReachesQuWork(t *testing.T) {
	body := providerInput(t, `{"system":[{"type":"text","text":"sys"}],"messages":[{"role":"user","content":"hi"}],"effort":"high"}`)
	dst, err := providerChatBody("quwork", "messages", "deepseek-flash", body)
	if err != nil {
		t.Fatal(err)
	}
	if providerRequestEffort("messages", body) != "high" ||
		dst["reasoning_effort"] != "high" || chatMap(dst["thinking"])["type"] != "enabled" {
		t.Fatalf("messages effort lost: %#v", dst)
	}
}

func TestDeepRequestQuWorkTelemetry(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var in map[string]any
		if json.NewDecoder(r.Body).Decode(&in) != nil {
			t.Error("bad QuWork request body")
			return
		}
		if in["model"] != "deepseek-flash" || in["stream"] != true ||
			in["reasoning_effort"] != "high" || chatMap(in["thinking"])["type"] != "enabled" {
			t.Errorf("QuWork wire body mismatch: %#v", in)
		}
		w.Header().Set("Content-Type", "text/event-stream")
		flush := func() {
			if f, ok := w.(http.Flusher); ok {
				f.Flush()
			}
		}
		time.Sleep(40 * time.Millisecond)
		io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"think\"}}]}\n\n")
		flush()
		time.Sleep(30 * time.Millisecond)
		io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"hi\"}}]}\n\n")
		flush()
		time.Sleep(20 * time.Millisecond)
		io.WriteString(w, "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\ndata: {\"choices\":[],\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":2,\"total_tokens\":5}}\n\ndata: [DONE]\n\n")
	}))
	defer server.Close()

	g := newGateway(bootstrap{Token: "local", Epoch: "test", Internal: "http://127.0.0.1:1", NativeRoutes: []string{"chat"}})
	defer g.transport.CloseIdleConnections()
	defer g.upstream.CloseIdleConnections()
	dbFile := mediaDB(t)
	g.deep = mediaEngine(t, dbFile, "test")
	g.deep.standalone = true
	p := &deepPolicy{Default: "quwork"}
	p.Limit, p.WaitMS = 4, 2000
	p.Keys = []dispatch.Key{{ID: "key", Enabled: true, Secret: "synthetic", Realm: "quwork"}}
	p.Accounts = []dispatch.Account{{
		UID: "17425", Realm: "quwork", Enabled: true, URL: server.URL,
		Models: quworkModelIDs(),
		Headers: map[string]string{
			"Authorization": "Bearer sk-fixture", "User-Agent": defaultQuWorkUserAgent,
			"X-QuWork-Chat-Env": "prod", "X-QuWork-Chat-Version": "1.0",
		},
	}}
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	body := `{"model":"deepseek-flash","messages":[{"role":"user","content":"hi"}],"stream":true,"reasoning_effort":"high"}`
	req := httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer synthetic")
	rec := httptest.NewRecorder()
	g.deepRequest(rec, req, "chat")
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), "hi") {
		t.Fatalf("QuWork request got %d: %s", rec.Code, rec.Body.String())
	}
	db, err := sql.Open("sqlite", dbFile)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var raw []byte
	if err := db.QueryRow("SELECT raw FROM events ORDER BY id DESC LIMIT 1").Scan(&raw); err != nil {
		t.Fatal(err)
	}
	var row map[string]any
	if err := json.Unmarshal(raw, &row); err != nil {
		t.Fatal(err)
	}
	ttft, _ := row["ttft_ms"].(float64)
	gen, _ := row["gen_ms"].(float64)
	tps, _ := row["tokens_per_sec"].(float64)
	if row["reasoning_effort"] != "high" || ttft < 30 || gen <= 0 || tps <= 0 {
		t.Fatalf("QuWork telemetry missing: %#v", row)
	}
}

func TestQuWorkUnifiedAliasInAllRealmCatalog(t *testing.T) {
	// v2.9.4 上游 catalogAliases 新增 realm=="" 的全出口分支，枚举 realm 时
	// 必须带上本地的 quwork，否则 /v1/models 全出口视图丢失统一模型别名。
	p := &deepPolicy{routingPolicy: routingPolicy{UnifiedModelsEnabled: true,
		UnifiedModels: map[string]map[string]string{"deepseek-v4.1-flash": {"quwork": "deepseek-flash"}}}}
	if got := catalogAliases(p, ""); got["deepseek-v4.1-flash"] != "deepseek-flash" {
		t.Fatalf("all-realm catalog alias lost quwork target: %#v", got)
	}
	if got := catalogAliases(p, "quwork"); got["deepseek-v4.1-flash"] != "deepseek-flash" {
		t.Fatalf("quwork catalog alias lost: %#v", got)
	}
}
