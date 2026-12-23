package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

func phanthyTestKey(t *testing.T) (seed, public, spki string) {
	t.Helper()
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return phanthyB64(priv.Seed()), phanthyB64(pub), phanthyB64(phanthySPKIFromRaw(pub))
}

func phanthyTestToken(sub string, exp int64) string {
	body, _ := json.Marshal(map[string]any{"sub": sub, "exp": exp})
	return "access-fixture." + phanthyB64(body) + ".sig"
}

func phanthyTestNewState(t *testing.T) phanthyAuthState {
	t.Helper()
	idSeed, _, idPub := phanthyTestKey(t)
	devSeed, _, devPub := phanthyTestKey(t)
	infSeed, _, infPub := phanthyTestKey(t)
	now := time.Now().Unix()
	rawID, err := phanthyPublicFromSeed(idSeed)
	if err != nil {
		t.Fatal(err)
	}
	return phanthyAuthState{
		AccessToken: phanthyTestToken("phanthy-sub-1", now+3600), RefreshToken: "refresh-fixture",
		AccessExpiresAt: float64(now + 3600), IdentitySeed: idSeed, DeviceSeed: devSeed, InferenceSeed: infSeed,
		IdentityPublic: idPub, DevicePublic: devPub, InferencePublic: infPub,
		InstallationID: phanthyInstallationID(rawID), AccountScope: "scope-fixture",
		RegisteredAt: float64(now - 100), InferenceToken: "inference-fixture", InferenceExpiresAt: float64(now + 3600),
	}
}

func phanthyTestDoc(st phanthyAuthState) map[string]any {
	return map[string]any{
		"uid": "ph-test-uid", "name": "Phanthy Test", "account_scope": st.AccountScope,
		"access_token": st.AccessToken, "refresh_token": st.RefreshToken, "expires_at": st.AccessExpiresAt,
		"identity_seed": st.IdentitySeed, "device_seed": st.DeviceSeed, "inference_seed": st.InferenceSeed,
		"identity_public": st.IdentityPublic, "device_public": st.DevicePublic, "inference_public": st.InferencePublic,
		"installation_id": st.InstallationID, "registered_at": st.RegisteredAt,
		"inference_token": st.InferenceToken, "inference_expires_at": st.InferenceExpiresAt,
		"disabled": false, "manual_disabled": false, "cooldown_until": 0.0, "weight": 1,
		"disabled_models": []string{},
	}
}

func phanthyTestWriteCatalog(t *testing.T, dir string, n int) {
	t.Helper()
	specs := make([]map[string]any, 0, n)
	for i := 0; i < n; i++ {
		id := fmt.Sprintf("ph-test-%02d", i)
		if i == 0 {
			id = "deepseek-v4-1-flash-1214"
		}
		efforts := []string{}
		if i%3 == 0 {
			efforts = []string{"off", "low", "high"}
		}
		specs = append(specs, map[string]any{
			"id": id, "name": "Test " + id, "contextWindow": 100000 + i, "maxTokens": 1000 + i,
			"input": []string{"text"}, "reasoningEfforts": efforts, "rate": 0.5,
		})
	}
	if err := os.MkdirAll(filepath.Join(dir, "phanthy"), 0o700); err != nil {
		t.Fatal(err)
	}
	saveAuthority(t, filepath.Join(dir, "phanthy", "catalog.json"), map[string]any{
		"fetched_at": time.Now().Unix(), "specs": specs, "default_model": "ph-test-01",
	})
}

func phanthyTestSHA(raw []byte) string {
	sum := sha256.Sum256(raw)
	return base64.RawURLEncoding.EncodeToString(sum[:])
}

func phanthyTestPublicFromSeed(seed string) ed25519.PublicKey {
	raw, err := phanthyDecodeB64(seed)
	if err != nil || len(raw) != ed25519.SeedSize {
		return nil
	}
	return ed25519.NewKeyFromSeed(raw).Public().(ed25519.PublicKey)
}

func phanthyTestVerifyV1(r *http.Request, raw []byte, st phanthyAuthState, idem string) bool {
	ts := r.Header.Get("X-Desktop-Timestamp")
	nonce := r.Header.Get("X-Desktop-Nonce")
	if r.Header.Get("X-Desktop-Installation-Id") != st.InstallationID {
		return false
	}
	canonical := strings.Join([]string{"v1", r.Method, r.URL.Path, ts, nonce, phanthyTestSHA(raw), idem}, "\n")
	sig, err := base64.RawURLEncoding.DecodeString(r.Header.Get("X-Desktop-Signature"))
	if err != nil {
		return false
	}
	return ed25519.Verify(phanthyTestPublicFromSeed(st.IdentitySeed), []byte(canonical), sig)
}

func phanthyTestVerifyProof(r *http.Request, raw []byte, st phanthyAuthState) bool {
	h := r.Header
	if h.Get("Authorization") != "Bearer "+st.AccessToken || h.Get("X-Phanthy-Desktop-Session") != st.InferenceToken {
		return false
	}
	requestID := h.Get("X-Phanthy-Request")
	session := h.Get("X-Phanthy-Session")
	if requestID == "" || requestID != h.Get("X-Request-Id") || session == "" || session != h.Get("X-Claude-Code-Session-Id") {
		return false
	}
	canonical := strings.Join([]string{
		"desktop-inference-v2", "POST", "/v1/messages", h.Get("X-Phanthy-Proof-Timestamp"),
		h.Get("X-Phanthy-Proof-Nonce"), phanthyTestSHA(raw), phanthyTestSHA([]byte(h.Get("Authorization"))),
		phanthyTestSHA([]byte(h.Get("X-Phanthy-Desktop-Session"))), h.Get("X-Request-Id"),
		h.Get("X-Claude-Code-Session-Id"), h.Get("X-Phanthy-Expert-Id"), h.Get("X-Phanthy-Skill-Names"),
	}, "\n")
	sig, err := base64.RawURLEncoding.DecodeString(h.Get("X-Phanthy-Proof-Signature"))
	if err != nil {
		return false
	}
	// Deliberately derive the public key from the private test seed with
	// crypto/ed25519 only; production helpers are not used for this check.
	seed, err := base64.RawURLEncoding.DecodeString(st.InferenceSeed)
	if err != nil || len(seed) != ed25519.SeedSize {
		return false
	}
	return ed25519.Verify(ed25519.NewKeyFromSeed(seed).Public().(ed25519.PublicKey), []byte(canonical), sig)
}

type phanthyTestUpstream struct {
	t                                                                *testing.T
	server                                                           *httptest.Server
	state                                                            phanthyAuthState
	sub                                                              string
	mode                                                             string
	force403                                                         int
	failStatus                                                       int
	failCode                                                         string
	qualityCalls, summaryCalls, chatCalls, tokenCalls, registrations int
	injectedFails                                                    int
	lastChat                                                         providerObject
	cacheRead, cacheWrite                                            int
}

func newPhanthyTestUpstream(t *testing.T, st phanthyAuthState) *phanthyTestUpstream {
	u := &phanthyTestUpstream{t: t, state: st, sub: "phanthy-sub-1", mode: "text"}
	u.server = httptest.NewServer(http.HandlerFunc(u.handle))
	t.Cleanup(u.server.Close)
	return u
}

func (u *phanthyTestUpstream) send(w http.ResponseWriter, status int, obj any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(obj)
}

func (u *phanthyTestUpstream) bad(w http.ResponseWriter, status int, message, code string) {
	u.send(w, status, map[string]any{"error": map[string]any{"message": message, "code": code}})
}

func (u *phanthyTestUpstream) handle(w http.ResponseWriter, r *http.Request) {
	raw, _ := io.ReadAll(io.LimitReader(r.Body, 8<<20))
	switch r.URL.Path {
	case "/api/phanthy_code/task_quality":
		u.qualityCalls++
		if r.Header.Get("Authorization") != "Bearer "+u.state.AccessToken {
			u.bad(w, 401, "bad access token", "")
			return
		}
		var body map[string]any
		if json.Unmarshal(raw, &body) != nil || chatNumber(body["schemaVersion"]) != 1 || body["product"] != "phanthy_work" {
			u.bad(w, 400, "bad task_quality schema", "")
			return
		}
		material, _ := json.Marshal([]string{"task-quality", u.sub})
		sum := sha256.Sum256(material)
		if body["ownerKey"] != hex.EncodeToString(sum[:]) {
			u.bad(w, 409, "bad ownerKey", "")
			return
		}
		u.send(w, 200, map[string]any{"schemaVersion": 1, "acknowledged": []any{}})
	case "/oauth/token":
		u.tokenCalls++
		form, _ := url.ParseQuery(string(raw))
		if form.Get("grant_type") != "refresh_token" || form.Get("client_id") != phanthyClientID ||
			form.Get("refresh_token") != u.state.RefreshToken {
			u.bad(w, 400, "invalid_grant", "invalid_grant")
			return
		}
		exp := time.Now().Unix() + 3600
		u.state.AccessToken = phanthyTestToken(u.sub, exp)
		u.state.AccessExpiresAt = float64(exp)
		u.state.RefreshToken = "refresh-fixture-2"
		u.send(w, 200, map[string]any{"access_token": u.state.AccessToken, "refresh_token": u.state.RefreshToken, "expires_in": 3600})
	case "/api/oauth/activities/summary":
		u.summaryCalls++
		if !phanthyTestVerifyV1(r, raw, u.state, "") {
			u.bad(w, 403, "bad v1 signature", "")
			return
		}
		var body map[string]any
		_ = json.Unmarshal(raw, &body)
		if body["inference_public_key"] != u.state.InferencePublic {
			u.bad(w, 400, "inference key mismatch", "")
			return
		}
		u.state.InferenceToken = fmt.Sprintf("inference-%d", u.summaryCalls)
		u.state.InferenceExpiresAt = float64(time.Now().Unix() + 3600)
		u.send(w, 200, map[string]any{"desktop_inference_token": u.state.InferenceToken})
	case "/api/oauth/desktop-installations/register":
		u.registrations++
		if !phanthyTestVerifyV1(r, raw, u.state, r.Header.Get("Idempotency-Key")) ||
			r.Header.Get("Idempotency-Key") != "register:"+u.state.InstallationID {
			u.bad(w, 403, "bad v1 signature", "")
			return
		}
		var body map[string]any
		_ = json.Unmarshal(raw, &body)
		if chatString(body["public_key"]) != u.state.IdentityPublic ||
			chatString(body["device_public_key"]) != u.state.DevicePublic ||
			chatString(body["inference_public_key"]) != u.state.InferencePublic ||
			chatString(body["platform"]) != phanthyPlatform() {
			u.bad(w, 400, "bad registration body", "")
			return
		}
		canonical := strings.Join([]string{"desktop-device-v1", u.state.AccountScope, u.state.InstallationID,
			u.state.IdentityPublic, u.state.InferencePublic, r.Header.Get("X-Desktop-Timestamp"),
			r.Header.Get("X-Desktop-Nonce")}, "\n")
		sig, _ := base64.RawURLEncoding.DecodeString(chatString(body["device_signature"]))
		seed, _ := base64.RawURLEncoding.DecodeString(u.state.DeviceSeed)
		if len(seed) != ed25519.SeedSize || !ed25519.Verify(ed25519.NewKeyFromSeed(seed).Public().(ed25519.PublicKey), []byte(canonical), sig) {
			u.bad(w, 403, "bad device signature", "")
			return
		}
		u.send(w, 200, map[string]any{"ok": true})
	case "/v1/messages":
		if !phanthyTestVerifyProof(r, raw, u.state) {
			u.bad(w, 403, "bad inference proof", "request_not_authorized")
			return
		}
		if u.force403 > 0 {
			u.force403--
			u.injectedFails++
			u.bad(w, 403, "inference token expired", "request_not_authorized")
			return
		}
		if u.failStatus != 0 {
			status, code := u.failStatus, u.failCode
			u.failStatus, u.failCode = 0, ""
			u.injectedFails++
			u.bad(w, status, "forced upstream failure", code)
			return
		}
		var body map[string]any
		if json.Unmarshal(raw, &body) != nil {
			u.bad(w, 400, "bad json", "")
			return
		}
		u.chatCalls++
		u.lastChat = body
		cli, err := base64.RawURLEncoding.DecodeString(r.Header.Get("X-Phanthy-Cli-Device"))
		var fingerprint map[string]any
		if err != nil || json.Unmarshal(cli, &fingerprint) != nil || fingerprint["cliVersion"] != "0.2.21" {
			u.bad(w, 400, "bad cli device", "")
			return
		}
		u.writeChatSSE(w)
	default:
		u.bad(w, 404, "unknown path", "")
	}
}

type phanthyTestEvent struct {
	name string
	data map[string]any
}

func (u *phanthyTestUpstream) writeChatSSE(w http.ResponseWriter) {
	startUsage := map[string]any{"input_tokens": 3}
	if u.cacheRead > 0 || u.cacheWrite > 0 {
		startUsage["cache_read_input_tokens"] = 0
		startUsage["cache_creation_input_tokens"] = 0
	}
	events := []phanthyTestEvent{{"message_start", map[string]any{"type": "message_start", "message": map[string]any{
		"id": "msg_fake", "usage": startUsage,
	}}}}
	outputTokens := 1
	switch u.mode {
	case "thinking":
		outputTokens = 3
		events = append(events,
			phanthyTestEvent{"content_block_start", map[string]any{"type": "content_block_start", "index": 0, "content_block": map[string]any{"type": "thinking", "thinking": ""}}},
			phanthyTestEvent{"content_block_delta", map[string]any{"type": "content_block_delta", "index": 0, "delta": map[string]any{"type": "thinking_delta", "thinking": "思考一下"}}},
			phanthyTestEvent{"content_block_stop", map[string]any{"type": "content_block_stop", "index": 0}},
			phanthyTestEvent{"content_block_start", map[string]any{"type": "content_block_start", "index": 1, "content_block": map[string]any{"type": "text", "text": ""}}},
			phanthyTestEvent{"content_block_delta", map[string]any{"type": "content_block_delta", "index": 1, "delta": map[string]any{"type": "text_delta", "text": "OK"}}},
			phanthyTestEvent{"content_block_stop", map[string]any{"type": "content_block_stop", "index": 1}},
			phanthyTestEvent{"message_delta", map[string]any{"type": "message_delta", "delta": map[string]any{"stop_reason": "end_turn"}, "usage": map[string]any{"output_tokens": outputTokens}}},
		)
	case "tool":
		outputTokens = 2
		events = append(events,
			phanthyTestEvent{"content_block_start", map[string]any{"type": "content_block_start", "index": 0, "content_block": map[string]any{"type": "tool_use", "id": "toolu_1", "name": "get_time", "input": map[string]any{}}}},
			phanthyTestEvent{"content_block_delta", map[string]any{"type": "content_block_delta", "index": 0, "delta": map[string]any{"type": "input_json_delta", "partial_json": `{"city":"Paris"}`}}},
			phanthyTestEvent{"content_block_stop", map[string]any{"type": "content_block_stop", "index": 0}},
			phanthyTestEvent{"message_delta", map[string]any{"type": "message_delta", "delta": map[string]any{"stop_reason": "tool_use"}, "usage": map[string]any{"output_tokens": outputTokens}}},
		)
	default:
		events = append(events,
			phanthyTestEvent{"content_block_start", map[string]any{"type": "content_block_start", "index": 0, "content_block": map[string]any{"type": "text", "text": ""}}},
			phanthyTestEvent{"content_block_delta", map[string]any{"type": "content_block_delta", "index": 0, "delta": map[string]any{"type": "text_delta", "text": "PONG"}}},
			phanthyTestEvent{"content_block_stop", map[string]any{"type": "content_block_stop", "index": 0}},
			phanthyTestEvent{"message_delta", map[string]any{"type": "message_delta", "delta": map[string]any{"stop_reason": "end_turn"}, "usage": map[string]any{"output_tokens": outputTokens}}},
		)
	}
	if u.cacheRead > 0 || u.cacheWrite > 0 {
		for i := range events {
			if events[i].name != "message_delta" {
				continue
			}
			usage := chatMap(events[i].data["usage"])
			usage["input_tokens"] = 100
			usage["cache_read_input_tokens"] = u.cacheRead
			usage["cache_creation_input_tokens"] = u.cacheWrite
			usage["billing_usage"] = map[string]any{"openai_usage": map[string]any{
				"prompt_tokens":         100 + u.cacheRead + u.cacheWrite,
				"prompt_tokens_details": map[string]any{"cached_tokens": u.cacheRead},
			}}
		}
	}
	events = append(events, phanthyTestEvent{"message_stop", map[string]any{"type": "message_stop"}})
	w.Header().Set("Content-Type", "text/event-stream")
	w.WriteHeader(200)
	for _, ev := range events {
		encoded, _ := json.Marshal(ev.data)
		_, _ = fmt.Fprintf(w, "event: %s\ndata: %s\n\n", ev.name, encoded)
	}
}

func TestDeepProviderPhanthyCacheUsage(t *testing.T) {
	st := phanthyTestNewState(t)
	u := newPhanthyTestUpstream(t, st)
	u.cacheRead, u.cacheWrite = 8000, 1000
	account := phanthyTestAccount(st)
	account.URL = u.server.URL + "/v1/messages"
	g := &gateway{upstream: newUpstreamTransport()}
	defer g.upstream.CloseIdleConnections()
	cases := []struct {
		route, body string
		stream      bool
	}{
		{"chat", `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":false}`, false},
		{"chat", `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":true}`, true},
		{"responses", `{"model":"Phanthy-fast","input":"hi","stream":false}`, false},
		{"messages", `{"model":"Phanthy-fast","max_tokens":32,"messages":[{"role":"user","content":"hi"}],"stream":false}`, false},
	}
	for i, tc := range cases {
		w := httptest.NewRecorder()
		req := httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil)
		usage, status, err := g.deepProvider(w, req, account, tc.route, providerInput(t, tc.body), "Phanthy-fast")
		if err != nil || status != 200 || w.Code != 200 {
			t.Fatalf("case %d %s stream=%v: status=%d code=%d err=%v body=%s", i, tc.route, tc.stream, status, w.Code, err, w.Body.String())
		}
		if chatNumber(usage["prompt_tokens"]) != 9100 || chatNumber(usage["total_tokens"]) != 9101 ||
			chatNumber(usage["cached_tokens"]) != 8000 || chatNumber(usage["prompt_cache_write_tokens"]) != 1000 {
			t.Fatalf("case %d %s stream=%v: bad cache usage: %#v", i, tc.route, tc.stream, usage)
		}
		if tc.route == "messages" && !strings.Contains(w.Body.String(), `"cache_read_input_tokens":8000`) {
			t.Fatalf("case %d messages body missing cache_read_input_tokens: %s", i, w.Body.String())
		}
	}
}

func phanthyTestAccount(st phanthyAuthState) dispatch.Account {
	return dispatch.Account{
		UID: "ph-test-uid", Realm: "phanthy", Enabled: true,
		URL: "https://example.invalid/v1/messages", Models: phanthyModelIDs(""),
		Headers: map[string]string{"Authorization": "Bearer " + st.AccessToken},
		Signing: st.signingMap(),
	}
}

func TestPhanthyRealmSettings(t *testing.T) {
	diskSettingsEnv(t)
	raw := `{"api_keys":[{"id":"ph","name":"new-api-phanthy","key":"fixture","enabled":true,"realm":"phanthy","account_mode":"rotation","rotation_accounts":["ph-test-uid"]}],
	"default_realm":"phanthy","realm_priority":["phanthy","intl"],"realm_fallback_enabled":true,"realm_fallback_chain":"phanthy>intl",
	"unified_models_enabled":true,"unified_models":{"deepseek-v4.1-flash":{"cn":"deepseek-v4.1-flash","phanthy":"deepseek-v4-1-flash-1214"}}}`
	var p deepPolicy
	if err := diskSettings([]byte(raw), &p); err != nil {
		t.Fatal(err)
	}
	if p.Default != "phanthy" || len(p.Keys) != 1 || p.Keys[0].Realm != "phanthy" ||
		!p.Keys[0].AllowsAccount("ph-test-uid") || !localSettings([]byte(raw), p.Keys) {
		t.Fatal("phanthy key/default routing not accepted")
	}
	if got := routeModel(&p, "deepseek-v4.1-flash", "phanthy"); got != "deepseek-v4-1-flash-1214" {
		t.Fatalf("phanthy unified route = %q", got)
	}
	if !slices.Contains(p.fallbacks()["phanthy"], "intl") {
		t.Fatal("phanthy fallback edge lost")
	}
	var bad deepPolicy
	if err := diskSettings([]byte(`{"api_keys":[{"id":"x","key":"x","enabled":true,"realm":"phanthy-typo"}]}`), &bad); !errors.Is(err, errDiskAuth) {
		t.Fatalf("unknown realm must still fail auth, got %v", err)
	}
}

func TestCheckDiskConfigAcceptsPhanthyKeyWithoutAccounts(t *testing.T) {
	diskSettingsEnv(t)
	dir := t.TempDir()
	raw := `{"api_keys":[{"id":"new-api-phanthy","name":"new-api-phanthy","key":"fixture-only","enabled":true,"realm":"phanthy"}],"phanthy":{"enabled":true}}`
	if err := os.WriteFile(filepath.Join(dir, "settings.json"), []byte(raw), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := checkDiskConfig(dir); err != nil {
		t.Fatalf("phanthy key with enabled exit and zero accounts should pass --check-config: %v", err)
	}
}

func TestPhanthyCatalogMetadata(t *testing.T) {
	dir := t.TempDir()
	phanthyTestWriteCatalog(t, dir, 20)
	meta, source := readCatalogMetadata(dir, "phanthy")
	if len(meta) != 20 || source["source"] != "remote" {
		t.Fatalf("catalog metadata count=%d source=%v", len(meta), source)
	}
	entry := catalogModelEntry("deepseek-v4-1-flash-1214", meta["deepseek-v4-1-flash-1214"])
	if entry["context_length"] != 100000 || entry["context_window"] != 100000 || entry["max_output_tokens"] != 1000 ||
		entry["supports_reasoning"] != true || entry["owned_by"] != "phanthy" || entry["provider"] != "phanthy" {
		t.Fatalf("phanthy metadata mismatch: %#v", entry)
	}
	if !slices.Equal(catalogStrings(entry["reasoning_efforts"]), []string{"off", "low", "high"}) {
		t.Fatalf("reasoning efforts mismatch: %#v", entry["reasoning_efforts"])
	}
	fallback, _ := readCatalogMetadata(t.TempDir(), "phanthy")
	if len(fallback) != len(phanthySeedModelSpecs) {
		t.Fatalf("fallback metadata count=%d", len(fallback))
	}
}

func TestDiskProvidersPhanthy(t *testing.T) {
	dir, cfg := diskProviderFixture(t)
	t.Setenv("WB_PHANTHY_BASE", "http://127.0.0.1:1/phanthy-test/")
	st := phanthyTestNewState(t)
	if err := os.Mkdir(filepath.Join(dir, "phanthy"), 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "phanthy", "ph-test.json")
	doc := phanthyTestDoc(st)
	saveAuthority(t, path, doc)
	phanthyTestWriteCatalog(t, dir, 20)
	cfg["phanthy"] = map[string]any{"enabled": true, "max_concurrent": 2}
	cfg["api_keys"] = []any{map[string]any{"id": "new-api-phanthy", "key": "local-phanthy", "realm": "phanthy", "enabled": true}}
	_, rows := diskProviderPolicy(t, dir, cfg)
	a, ok := rows["ph-test-uid"]
	if !ok {
		t.Fatal("Phanthy account missing from authoritative policy")
	}
	if a.URL != "http://127.0.0.1:1/phanthy-test/v1/messages" || a.Headers["Authorization"] != "Bearer "+st.AccessToken ||
		!maps.Equal(a.Signing, st.signingMap()) || len(a.Models) != 20 || !slices.Contains(a.Models, "deepseek-v4-1-flash-1214") ||
		a.MaxConcurrent != 2 || a.Expires != 0 {
		t.Fatalf("Phanthy account mismatch: %+v", a)
	}
	doc["disabled_models"] = []string{"deepseek-v4-1-flash-1214"}
	saveAuthority(t, path, doc)
	_, rows = diskProviderPolicy(t, dir, cfg)
	if slices.Contains(rows["ph-test-uid"].Models, "deepseek-v4-1-flash-1214") {
		t.Fatal("disabled Phanthy model republished")
	}
	doc["disabled_models"] = []string{}
	doc["manual_disabled"] = true
	saveAuthority(t, path, doc)
	_, rows = diskProviderPolicy(t, dir, cfg)
	if _, ok := rows["ph-test-uid"]; ok {
		t.Fatal("manually disabled Phanthy account republished")
	}
	doc["manual_disabled"] = false
	doc["cooldown_until"] = float64(time.Now().Unix() + 600)
	saveAuthority(t, path, doc)
	_, rows = diskProviderPolicy(t, dir, cfg)
	if _, ok := rows["ph-test-uid"]; ok {
		t.Fatal("cooling Phanthy account republished")
	}
	doc["cooldown_until"] = 0.0
	doc["identity_seed"] = ""
	saveAuthority(t, path, doc)
	_, rows = diskProviderPolicy(t, dir, cfg)
	if _, ok := rows["ph-test-uid"]; ok {
		t.Fatal("Phanthy account with missing signing credential republished")
	}
}

func TestDeepProviderPhanthyProtocols(t *testing.T) {
	st := phanthyTestNewState(t)
	u := newPhanthyTestUpstream(t, st)
	account := phanthyTestAccount(st)
	account.URL = u.server.URL + "/v1/messages"
	g := &gateway{upstream: newUpstreamTransport()}
	defer g.upstream.CloseIdleConnections()
	cases := []struct {
		route, body string
		stream      bool
	}{
		{"chat", `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":false}`, false},
		{"chat", `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":true}`, true},
		{"responses", `{"model":"Phanthy-fast","input":"hi","stream":false}`, false},
		{"responses", `{"model":"Phanthy-fast","input":"hi","stream":true}`, true},
		{"messages", `{"model":"Phanthy-fast","max_tokens":32,"messages":[{"role":"user","content":"hi"}],"stream":false}`, false},
		{"messages", `{"model":"Phanthy-fast","max_tokens":32,"messages":[{"role":"user","content":"hi"}],"stream":true}`, true},
	}
	for i, tc := range cases {
		w := httptest.NewRecorder()
		req := httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil)
		usage, status, err := g.deepProvider(w, req, account, tc.route, providerInput(t, tc.body), "Phanthy-fast")
		if err != nil || status != 200 || w.Code != 200 {
			t.Fatalf("case %d %s stream=%v: status=%d code=%d err=%v body=%s", i, tc.route, tc.stream, status, w.Code, err, w.Body.String())
		}
		if !strings.Contains(w.Body.String(), "PONG") || chatNumber(usage["total_tokens"]) != 4 {
			t.Fatalf("case %d bad result: usage=%v body=%s", i, usage, w.Body.String())
		}
	}
	if u.chatCalls != len(cases) || u.qualityCalls != len(cases) {
		t.Fatalf("calls chat=%d quality=%d", u.chatCalls, u.qualityCalls)
	}
	if u.lastChat["max_tokens"] != float64(16000) || u.lastChat["stream"] != true {
		t.Fatalf("upstream body max/stream mismatch: %#v", u.lastChat)
	}
	msgs := chatList(u.lastChat["messages"])
	blocks, blocksOK := chatMap(msgs[0])["content"].([]any)
	if len(msgs) != 1 || !blocksOK || len(blocks) == 0 {
		t.Fatalf("upstream messages are not Anthropic blocks: %#v", u.lastChat["messages"])
	}
}

func TestDeepProviderPhanthyThinkingAndTools(t *testing.T) {
	for _, mode := range []string{"thinking", "tool"} {
		t.Run(mode, func(t *testing.T) {
			st := phanthyTestNewState(t)
			u := newPhanthyTestUpstream(t, st)
			u.mode = mode
			account := phanthyTestAccount(st)
			account.URL = u.server.URL + "/v1/messages"
			g := &gateway{upstream: newUpstreamTransport()}
			defer g.upstream.CloseIdleConnections()
			body := providerInput(t, `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":false,"reasoning_effort":"high","tools":[{"type":"function","function":{"name":"get_time","description":"clock","parameters":{"type":"object","properties":{"city":{"type":"string"}}}}}]}`)
			w := httptest.NewRecorder()
			_, status, err := g.deepProvider(w, httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil), account, "chat", body, "Phanthy-fast")
			if err != nil || status != 200 || w.Code != 200 {
				t.Fatalf("status=%d code=%d err=%v body=%s", status, w.Code, err, w.Body.String())
			}
			if mode == "thinking" && (!strings.Contains(w.Body.String(), "reasoning_content") || !strings.Contains(w.Body.String(), "思考一下")) {
				t.Fatalf("thinking missing: %s", w.Body.String())
			}
			if mode == "tool" && (!strings.Contains(w.Body.String(), "tool_calls") || !strings.Contains(w.Body.String(), "get_time") || !strings.Contains(w.Body.String(), "Paris")) {
				t.Fatalf("tool call missing: %s", w.Body.String())
			}
			if u.lastChat["thinking"] == nil || chatString(chatMap(u.lastChat["output_config"])["effort"]) != "high" {
				t.Fatalf("thinking fields missing: %#v", u.lastChat)
			}
		})
	}
}

func TestDeepProviderPhanthy403RenewAndErrors(t *testing.T) {
	st := phanthyTestNewState(t)
	u := newPhanthyTestUpstream(t, st)
	account := phanthyTestAccount(st)
	account.URL = u.server.URL + "/v1/messages"
	g := &gateway{upstream: newUpstreamTransport()}
	defer g.upstream.CloseIdleConnections()
	body := providerInput(t, `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":false}`)
	u.force403 = 1
	w := httptest.NewRecorder()
	_, status, err := g.deepProvider(w, httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil), account, "chat", body, "Phanthy-fast")
	if err != nil || status != 200 || w.Code != 200 || u.summaryCalls != 1 || u.qualityCalls != 1 {
		t.Fatalf("403 retry failed: status=%d code=%d err=%v summary=%d quality=%d", status, w.Code, err, u.summaryCalls, u.qualityCalls)
	}
	st = u.state
	account = phanthyTestAccount(st)
	account.URL = u.server.URL + "/v1/messages"
	for _, code := range []int{401, 429} {
		u.failStatus, u.failCode = code, "forced"
		w = httptest.NewRecorder()
		_, status, err = g.deepProvider(w, httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil), account, "chat", body, "Phanthy-fast")
		if err == nil || status != code || w.Body.Len() != 0 || strings.Contains(err.Error(), st.AccessToken) || strings.Contains(err.Error(), st.InferenceToken) {
			t.Fatalf("code %d not semantic: status=%d code=%d err=%v", code, status, w.Code, err)
		}
	}
	missing := phanthyTestAccount(st)
	missing.Signing = map[string]string{}
	w = httptest.NewRecorder()
	_, status, err = g.deepProvider(w, httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil), missing, "chat", body, "Phanthy-fast")
	if err == nil || status != 401 || w.Body.Len() != 0 {
		t.Fatalf("missing credential status=%d code=%d err=%v", status, w.Code, err)
	}
}

func TestDeepProviderPhanthyTokenRefreshAndRegistrationPersist(t *testing.T) {
	dir := t.TempDir()
	st := phanthyTestNewState(t)
	st.AccessExpiresAt = float64(time.Now().Unix() - 10)
	st.RegisteredAt = 0
	if err := os.MkdirAll(filepath.Join(dir, "phanthy"), 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "phanthy", "ph-test.json")
	saveAuthority(t, path, phanthyTestDoc(st))
	u := newPhanthyTestUpstream(t, st)
	account := phanthyTestAccount(st)
	account.URL = u.server.URL + "/v1/messages"
	g := &gateway{upstream: newUpstreamTransport()}
	defer g.upstream.CloseIdleConnections()
	d := &deepEngine{}
	d.policy.Store(&deepPolicy{AccountsDir: dir})
	g.deep = d
	w := httptest.NewRecorder()
	body := providerInput(t, `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}],"stream":false}`)
	_, status, err := g.deepProvider(w, httptest.NewRequest(http.MethodPost, "http://example.test/v1/chat/completions", nil), account, "chat", body, "Phanthy-fast")
	if err != nil || status != 200 || w.Code != 200 {
		t.Fatalf("refresh/register failed: status=%d code=%d err=%v body=%s", status, w.Code, err, w.Body.String())
	}
	if u.tokenCalls != 1 || u.registrations != 1 || u.chatCalls != 1 {
		t.Fatalf("calls token=%d register=%d chat=%d", u.tokenCalls, u.registrations, u.chatCalls)
	}
	raw, _ := os.ReadFile(path)
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if doc["access_token"] != u.state.AccessToken || doc["refresh_token"] != "refresh-fixture-2" ||
		chatNumber(doc["registered_at"]) == 0 || chatNumber(doc["expires_at"]) <= float64(time.Now().Unix()) {
		t.Fatalf("auth persistence mismatch: %#v", doc)
	}
}

func phanthyTestDeepRequest(t *testing.T, g *gateway, p *deepPolicy, rec *httptest.ResponseRecorder, route, path, body string) {
	t.Helper()
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	req := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer synthetic")
	if !g.deepServe(rec, req) {
		t.Fatalf("%s %s was not handled by deepServe", route, path)
	}
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), "PONG") {
		t.Fatalf("%s %s got %d: %s", route, path, rec.Code, rec.Body.String())
	}
}

func TestDeepRequestPhanthyAllRoutes(t *testing.T) {
	st := phanthyTestNewState(t)
	u := newPhanthyTestUpstream(t, st)
	g := newGateway(bootstrap{Token: "local", Epoch: "test", Internal: "http://127.0.0.1:1",
		NativeRoutes: []string{"chat", "responses", "messages"}})
	defer g.transport.CloseIdleConnections()
	defer g.upstream.CloseIdleConnections()
	g.deep = mediaEngine(t, mediaDB(t), "test")
	g.deep.standalone = true
	p := &deepPolicy{Default: "phanthy", Features: map[string]bool{"messages": true}}
	p.Limit, p.WaitMS = 4, 2000
	p.Keys = []dispatch.Key{{ID: "key", Enabled: true, Secret: "synthetic", Realm: "phanthy"}}
	acct := phanthyTestAccount(st)
	acct.URL = u.server.URL + "/v1/messages"
	p.Accounts = []dispatch.Account{acct}
	cases := []struct{ route, path, body string }{
		{"chat", "/v1/chat/completions", `{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}]}`},
		{"responses", "/v1/responses", `{"model":"Phanthy-fast","input":"hi"}`},
		{"messages", "/v1/messages", `{"model":"Phanthy-fast","max_tokens":32,"messages":[{"role":"user","content":"hi"}]}`},
	}
	for _, tc := range cases {
		rec := httptest.NewRecorder()
		phanthyTestDeepRequest(t, g, p, rec, tc.route, tc.path, tc.body)
	}
	if u.chatCalls != 3 {
		t.Fatalf("deepRequest chat calls=%d", u.chatCalls)
	}
}

func TestDeepRequestPhanthyTokenRefreshReloadsPolicyImmediately(t *testing.T) {
	diskSettingsEnv(t)
	dir := t.TempDir()
	st := phanthyTestNewState(t)
	st.AccessExpiresAt = float64(time.Now().Unix() - 10)
	u := newPhanthyTestUpstream(t, st)
	t.Setenv("WB_PHANTHY_BASE", u.server.URL)
	if err := os.WriteFile(filepath.Join(dir, "settings.json"), []byte(
		`{"api_keys":[{"id":"key","key":"synthetic","enabled":true,"realm":"phanthy"}],"phanthy":{"enabled":true}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(dir, "phanthy"), 0o700); err != nil {
		t.Fatal(err)
	}
	authPath := filepath.Join(dir, "phanthy", "ph-test.json")
	saveAuthority(t, authPath, phanthyTestDoc(st))
	phanthyTestWriteCatalog(t, dir, 20)

	g := newGateway(bootstrap{Token: "local", Epoch: "test", Internal: "http://127.0.0.1:1", NativeRoutes: []string{"chat"}})
	defer g.transport.CloseIdleConnections()
	defer g.upstream.CloseIdleConnections()
	g.deep = mediaEngine(t, mediaDB(t), "test")
	g.deep.standalone = true
	w := diskWatcher{dir: dir, engine: g.deep}
	g.deep.localReload = w.reload
	if !w.readyPolicy() {
		t.Fatal("initial disk policy unavailable")
	}
	body := `{"model":"deepseek-v4-1-flash-1214","messages":[{"role":"user","content":"hi"}]}`
	for i := 0; i < 2; i++ {
		rec := httptest.NewRecorder()
		req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(body))
		req.Header.Set("Authorization", "Bearer synthetic")
		if !g.deepServe(rec, req) {
			t.Fatal("deepServe did not handle chat after token refresh")
		}
		if rec.Code != 200 || !strings.Contains(rec.Body.String(), "PONG") {
			t.Fatalf("request %d after token refresh got %d: %s", i+1, rec.Code, rec.Body.String())
		}
	}
	if u.tokenCalls == 0 {
		t.Fatal("expired access token was not refreshed through the fake upstream")
	}
	raw, _ := os.ReadFile(authPath)
	var doc map[string]any
	_ = json.Unmarshal(raw, &doc)
	if doc["access_token"] != u.state.AccessToken {
		t.Fatalf("refreshed access token not persisted: %#v", doc["access_token"])
	}
}

func TestDeepServerPhanthyModelsCatalog(t *testing.T) {
	dir := t.TempDir()
	phanthyTestWriteCatalog(t, dir, 20)
	g := newGateway(bootstrap{Token: "local", Epoch: "test", Internal: "http://127.0.0.1:1",
		NativeRoutes: []string{"chat", "responses", "messages"}})
	defer g.transport.CloseIdleConnections()
	defer g.upstream.CloseIdleConnections()
	g.deep = mediaEngine(t, mediaDB(t), "test")
	g.deep.standalone = true
	p := &deepPolicy{Default: "phanthy", AccountsDir: dir}
	p.Limit, p.WaitMS = 4, 2000
	p.Keys = []dispatch.Key{{ID: "key", Enabled: true, Secret: "synthetic", Realm: "phanthy"}}
	st := phanthyTestNewState(t)
	a := phanthyTestAccount(st)
	a.URL = "https://example.invalid/v1/messages"
	a.Models = phanthyModelIDs(dir)
	p.Accounts = []dispatch.Account{a}
	if !g.deep.install(p) {
		t.Fatal("install failed")
	}
	req := httptest.NewRequest(http.MethodGet, "/v1/models?realm=phanthy", nil)
	req.Header.Set("Authorization", "Bearer synthetic")
	rec := httptest.NewRecorder()
	if !g.deepServe(rec, req) || rec.Code != 200 {
		t.Fatalf("phanthy catalog status=%d body=%s", rec.Code, rec.Body.String())
	}
	var payload struct {
		Realm  string           `json:"realm"`
		Data   []map[string]any `json:"data"`
		Source map[string]any   `json:"catalog"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if payload.Realm != "phanthy" || len(payload.Data) != 20 || payload.Source["source"] != "remote" {
		t.Fatalf("catalog realm/data/source mismatch: %s", rec.Body.String())
	}
	ids := make([]string, 0, len(payload.Data))
	for _, item := range payload.Data {
		ids = append(ids, chatString(item["id"]))
	}
	if !slices.Contains(ids, "deepseek-v4-1-flash-1214") || !slices.Contains(ids, "ph-test-19") {
		t.Fatalf("catalog ids missing: %v", ids)
	}
	first := map[string]any(nil)
	for _, item := range payload.Data {
		if item["id"] == "deepseek-v4-1-flash-1214" {
			first = item
			break
		}
	}
	if first == nil {
		t.Fatal("deepseek-v4-1-flash-1214 metadata missing")
	}
	if first["context_window"] != float64(100000) || first["max_tokens"] != float64(1000) ||
		first["supports_reasoning"] != true || first["owned_by"] != "phanthy" || first["visible"] != true {
		t.Fatalf("catalog metadata mismatch: %#v", first)
	}
}

func TestDeepRequestPhanthyAccountFailover(t *testing.T) {
	for _, tc := range []struct {
		name  string
		setup func(*phanthyTestUpstream)
	}{
		{"401", func(u *phanthyTestUpstream) { u.failStatus = 401; u.failCode = "invalid_access_token" }},
		{"403", func(u *phanthyTestUpstream) { u.force403 = 2 }},
		{"429", func(u *phanthyTestUpstream) { u.failStatus = 429; u.failCode = "rate_limited" }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			st := phanthyTestNewState(t)
			u := newPhanthyTestUpstream(t, st)
			tc.setup(u)
			g := newGateway(bootstrap{Token: "local", Epoch: "test", Internal: "http://127.0.0.1:1", NativeRoutes: []string{"chat"}})
			defer g.transport.CloseIdleConnections()
			defer g.upstream.CloseIdleConnections()
			g.deep = mediaEngine(t, mediaDB(t), "test")
			g.deep.standalone = true
			p := &deepPolicy{Default: "phanthy"}
			p.Limit, p.WaitMS = 4, 2000
			p.Keys = []dispatch.Key{{ID: "key", Enabled: true, Secret: "synthetic", Realm: "phanthy",
				AccountMode: "rotation", RotationAccounts: []string{"ph-bad", "ph-good"}}}
			bad := phanthyTestAccount(st)
			bad.UID, bad.URL = "ph-bad", u.server.URL+"/v1/messages"
			good := bad
			good.UID = "ph-good"
			p.Accounts = []dispatch.Account{bad, good}
			rec := httptest.NewRecorder()
			phanthyTestDeepRequest(t, g, p, rec, "chat", "/v1/chat/completions",
				`{"model":"Phanthy-fast","messages":[{"role":"user","content":"hi"}]}`)
			if u.injectedFails == 0 || u.chatCalls != 1 {
				t.Fatalf("failover did not happen: injected=%d chat=%d quality=%d summary=%d",
					u.injectedFails, u.chatCalls, u.qualityCalls, u.summaryCalls)
			}
		})
	}
}

func TestPhanthySessionIDMatchesPythonAlgorithm(t *testing.T) {
	// Exact reference from backend/wb_phanthy._session_id("ph-test-uid", "session-fixture").
	if got := phanthySessionID("ph-test-uid", "session-fixture"); got != "ses_mArZqnOrDdoR4ZOTMBkJi30000" {
		t.Fatalf("session id %q", got)
	}
}
