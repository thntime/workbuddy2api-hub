package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

// 所有 Phanthy 账号共享一把短期凭据锁。它只保护 token 刷新和写回，
// 不保护上游聊天；charging/并发仍由 dispatch 管。
var phanthyAuthMu sync.Mutex

func phanthyStatusFor(err error) int {
	var pe *providerHTTPError
	if errors.As(err, &pe) && pe.status >= 400 && pe.status <= 599 {
		return pe.status
	}
	return 502
}

func phanthyBearerToken(headers map[string]string) string {
	for key, value := range headers {
		if strings.EqualFold(key, "Authorization") {
			value = strings.TrimSpace(value)
			if len(value) > 7 && strings.EqualFold(value[:7], "Bearer ") {
				return strings.TrimSpace(value[7:])
			}
			return ""
		}
	}
	return ""
}

func phanthyBaseURL(endpoint string) string {
	endpoint = strings.TrimRight(strings.TrimSpace(endpoint), "/")
	return strings.TrimRight(strings.TrimSuffix(endpoint, "/v1/messages"), "/")
}

func phanthyErrorFromResponse(status int, raw []byte) *providerHTTPError {
	code, msg := parseProviderError(raw)
	if msg == "" {
		msg = fmt.Sprintf("Phanthy HTTP %d", status)
	}
	if status < 400 || status > 599 {
		status = 502
	}
	return &providerHTTPError{status: status, code: code, message: msg}
}

func (g *gateway) phanthyDo(ctx context.Context, method, target string, headers map[string]string, body []byte, timeout time.Duration) (int, []byte, error) {
	if g.upstream == nil {
		return 0, nil, errors.New("phanthy transport unavailable")
	}
	callCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	var rdr io.Reader
	if body != nil {
		rdr = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(callCtx, method, target, rdr)
	if err != nil {
		return 0, nil, err
	}
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	req.Header.Set("Accept-Encoding", "identity")
	res, err := g.upstream.RoundTrip(req)
	if err != nil {
		return 0, nil, err
	}
	defer res.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(res.Body, 16<<20))
	if err != nil {
		return res.StatusCode, nil, err
	}
	return res.StatusCode, raw, nil
}

func phanthyV1Headers(st phanthyAuthState, method, path string, raw []byte, idempotency, timestamp, nonce string) (map[string]string, error) {
	canonical := strings.Join([]string{
		"v1", strings.ToUpper(method), path, timestamp, nonce, phanthySHA256B64(raw), idempotency,
	}, "\n")
	sig, err := phanthySign(st.IdentitySeed, []byte(canonical))
	if err != nil {
		return nil, err
	}
	return map[string]string{
		"x-desktop-installation-id": st.InstallationID,
		"x-desktop-timestamp":       timestamp,
		"x-desktop-nonce":           nonce,
		"x-desktop-signature":       sig,
	}, nil
}

func phanthyProofHeaders(st phanthyAuthState, raw []byte, sessionID string) (map[string]string, error) {
	timestamp := phanthyNowMS()
	nonce, err := phanthyRandomB64(24)
	if err != nil {
		return nil, err
	}
	requestID, err := phanthyRequestID()
	if err != nil {
		return nil, err
	}
	authz := "Bearer " + st.AccessToken
	canonical := strings.Join([]string{
		"desktop-inference-v2", "POST", "/v1/messages", timestamp, nonce,
		phanthySHA256B64(raw), phanthySHA256B64([]byte(authz)), phanthySHA256B64([]byte(st.InferenceToken)),
		requestID, sessionID, "", "",
	}, "\n")
	sig, err := phanthySign(st.InferenceSeed, []byte(canonical))
	if err != nil {
		return nil, err
	}
	return map[string]string{
		"authorization":             authz,
		"content-type":              "application/json",
		"accept":                    "text/event-stream",
		"user-agent":                phanthyInferenceUA,
		"anthropic-version":         "2023-06-01",
		"x-phanthy-client-source":   "cli",
		"x-phanthy-product":         "phanthy_code",
		"x-phanthy-client":          "cli",
		"x-phanthy-project":         "global",
		"x-phanthy-session":         sessionID,
		"x-phanthy-request":         requestID,
		"x-phanthy-cli-device":      phanthyCLIDeviceHeader(time.Now()),
		"x-request-id":              requestID,
		"x-claude-code-session-id":  sessionID,
		"x-phanthy-desktop-session": st.InferenceToken,
		"x-phanthy-proof-timestamp": timestamp,
		"x-phanthy-proof-nonce":     nonce,
		"x-phanthy-proof-signature": sig,
	}, nil
}

func phanthyAuthStateFromDisk(d diskCredential) phanthyAuthState {
	s := phanthyAuthState{
		AccessToken:        strings.TrimSpace(d.AccessToken),
		RefreshToken:       d.RefreshToken,
		AccessExpiresAt:    float64(localEpoch(d.ExpiresAt)),
		IdentitySeed:       d.IdentitySeed,
		DeviceSeed:         d.DeviceSeed,
		InferenceSeed:      d.InferenceSeed,
		IdentityPublic:     d.IdentityPublic,
		DevicePublic:       d.DevicePublic,
		InferencePublic:    d.InferencePublic,
		InstallationID:     d.InstallationID,
		AccountScope:       d.PhanthyScope,
		RegisteredAt:       d.RegisteredAt,
		InferenceToken:     d.InferenceToken,
		InferenceExpiresAt: d.InferenceExpiresAt,
	}
	if s.AccessExpiresAt < 0 {
		s.AccessExpiresAt = 0
	}
	return s
}

func phanthyFindAuthFile(accountsDir, uid string) string {
	if strings.TrimSpace(accountsDir) == "" || uid == "" {
		return ""
	}
	dir := filepath.Join(accountsDir, "phanthy")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return ""
	}
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasSuffix(name, ".json") || name == "catalog.json" || name == "state.json" || entry.IsDir() {
			continue
		}
		path := filepath.Join(dir, name)
		raw, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		var head struct {
			UID string `json:"uid"`
		}
		if json.Unmarshal(raw, &head) == nil && head.UID == uid {
			return path
		}
	}
	return ""
}

func phanthyPersistAuth(accountsDir, uid string, updates map[string]any) error {
	path := phanthyFindAuthFile(accountsDir, uid)
	if path == "" {
		return errors.New("phanthy auth file not found")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil || doc == nil {
		return errors.New("invalid phanthy auth file")
	}
	for key, value := range updates {
		doc[key] = value
	}
	encoded, err := json.Marshal(doc)
	if err != nil {
		return err
	}
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".wb-phanthy-*.tmp")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if err := tmp.Chmod(0o600); err == nil {
		if _, err = tmp.Write(encoded); err == nil {
			err = tmp.Sync()
		}
	}
	cerr := tmp.Close()
	if err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return os.Rename(tmpName, path)
}

func phanthyReloadState(accountsDir, uid string) (phanthyAuthState, bool) {
	if strings.TrimSpace(accountsDir) == "" {
		return phanthyAuthState{}, false
	}
	docs := readCredentials(filepath.Join(accountsDir, "phanthy"), "phanthy")
	d, ok := docs[uid]
	if !ok || d.file.path == "" {
		return phanthyAuthState{}, false
	}
	return phanthyAuthStateFromDisk(d), true
}

func (g *gateway) phanthyEnsureAccess(ctx context.Context, base, accountsDir, uid string, st *phanthyAuthState) error {
	if st.IdentitySeed == "" || !phanthyUsableSigning(*st) {
		return &providerHTTPError{status: 401, message: "Phanthy 签名凭据不完整"}
	}
	now := float64(time.Now().Unix())
	expires := st.AccessExpiresAt
	if expires == 0 {
		expires = phanthyJWTExp(st.AccessToken)
	}
	if st.AccessToken != "" && expires > now+60 {
		return nil
	}
	if st.RefreshToken == "" {
		return &providerHTTPError{status: 401, message: "Phanthy access token 已过期且没有 refresh_token，请重新登录"}
	}
	form := url.Values{}
	form.Set("grant_type", "refresh_token")
	form.Set("client_id", phanthyClientID)
	form.Set("refresh_token", st.RefreshToken)
	status, raw, err := g.phanthyDo(ctx, http.MethodPost, base+"/oauth/token", map[string]string{
		"accept": "application/json", "user-agent": phanthyDataUA,
		"content-type": "application/x-www-form-urlencoded",
	}, []byte(form.Encode()), 30*time.Second)
	if err != nil {
		return &providerHTTPError{status: 502, message: "Phanthy token refresh failed: " + err.Error()}
	}
	if status < 200 || status >= 300 {
		return phanthyErrorFromResponse(status, raw)
	}
	var data map[string]any
	if json.Unmarshal(raw, &data) != nil || data == nil {
		return &providerHTTPError{status: 502, message: "Phanthy token refresh returned invalid JSON"}
	}
	token := strings.TrimSpace(chatString(data["access_token"]))
	if token == "" {
		return &providerHTTPError{status: 401, message: "Phanthy token refresh missing access_token"}
	}
	ttl := chatNumber(data["expires_in"])
	if ttl <= 0 {
		ttl = 1800
	}
	if ttl < 1 {
		ttl = 1
	}
	if ttl > 864000 {
		ttl = 864000
	}
	st.AccessToken = token
	st.AccessExpiresAt = now + ttl
	updates := map[string]any{
		"access_token": token, "expires_at": st.AccessExpiresAt,
		"updated_at": float64(time.Now().Unix()),
	}
	if refreshed := strings.TrimSpace(chatString(data["refresh_token"])); refreshed != "" {
		st.RefreshToken = refreshed
		updates["refresh_token"] = refreshed
	}
	if err := phanthyPersistAuth(accountsDir, uid, updates); err != nil && accountsDir != "" {
		log.Printf("phanthy access token refresh not persisted: %v", err)
	}
	return nil
}

func (g *gateway) phanthyRegisterDevice(ctx context.Context, base, accountsDir, uid string, st *phanthyAuthState) error {
	if !phanthyUsableSigning(*st) {
		return &providerHTTPError{status: 401, message: "Phanthy 签名凭据不完整"}
	}
	timestamp := phanthyNowMS()
	nonce, err := phanthyRandomB64(24)
	if err != nil {
		return &providerHTTPError{status: 502, message: "Phanthy random source unavailable"}
	}
	canonical := strings.Join([]string{
		"desktop-device-v1", st.AccountScope, st.InstallationID, st.IdentityPublic,
		st.InferencePublic, timestamp, nonce,
	}, "\n")
	deviceSig, err := phanthySign(st.DeviceSeed, []byte(canonical))
	if err != nil {
		return &providerHTTPError{status: 401, message: "Phanthy device seed invalid"}
	}
	body, _ := json.Marshal(map[string]any{
		"public_key": st.IdentityPublic, "edition": "phanthy_work", "platform": phanthyPlatform(),
		"version": phanthyProfileClient, "device_public_key": st.DevicePublic,
		"device_signature": deviceSig, "inference_public_key": st.InferencePublic,
	})
	signed, err := phanthyV1Headers(*st, "POST", "/api/oauth/desktop-installations/register", body,
		"register:"+st.InstallationID, timestamp, nonce)
	if err != nil {
		return &providerHTTPError{status: 401, message: "Phanthy v1 signing failed"}
	}
	headers := map[string]string{
		"authorization": "Bearer " + st.AccessToken, "content-type": "application/json",
		"accept": "application/json", "user-agent": phanthyDataUA, "x-phanthy-client-source": "desktop",
		"idempotency-key": "register:" + st.InstallationID,
	}
	for k, v := range signed {
		headers[k] = v
	}
	status, raw, err := g.phanthyDo(ctx, http.MethodPost, base+"/api/oauth/desktop-installations/register", headers, body, 60*time.Second)
	if err != nil {
		return &providerHTTPError{status: 502, message: "Phanthy device registration request failed"}
	}
	if status < 200 || status >= 300 {
		return phanthyErrorFromResponse(status, raw)
	}
	st.RegisteredAt = float64(time.Now().Unix())
	if err := phanthyPersistAuth(accountsDir, uid, map[string]any{"registered_at": st.RegisteredAt}); err != nil && accountsDir != "" {
		log.Printf("phanthy device registration not persisted: %v", err)
	}
	return nil
}

func (g *gateway) phanthyRenewInference(ctx context.Context, base, accountsDir, uid string, st *phanthyAuthState) error {
	if err := g.phanthyEnsureAccess(ctx, base, accountsDir, uid, st); err != nil {
		return err
	}
	body, _ := json.Marshal(map[string]any{"inference_public_key": st.InferencePublic})
	timestamp := phanthyNowMS()
	nonce, err := phanthyRandomB64(24)
	if err != nil {
		return &providerHTTPError{status: 502, message: "Phanthy random source unavailable"}
	}
	signed, err := phanthyV1Headers(*st, "POST", "/api/oauth/activities/summary", body, "", timestamp, nonce)
	if err != nil {
		return &providerHTTPError{status: 401, message: "Phanthy v1 signing failed"}
	}
	headers := map[string]string{
		"authorization": "Bearer " + st.AccessToken, "content-type": "application/json",
		"accept": "application/json", "user-agent": phanthyDataUA, "x-phanthy-client-source": "desktop",
	}
	for k, v := range signed {
		headers[k] = v
	}
	status, raw, err := g.phanthyDo(ctx, http.MethodPost, base+"/api/oauth/activities/summary", headers, body, 60*time.Second)
	if err != nil {
		return &providerHTTPError{status: 502, message: "Phanthy inference token request failed"}
	}
	if status < 200 || status >= 300 {
		return phanthyErrorFromResponse(status, raw)
	}
	var data map[string]any
	if json.Unmarshal(raw, &data) != nil || data == nil {
		return &providerHTTPError{status: 502, message: "Phanthy inference token response invalid JSON"}
	}
	token := strings.TrimSpace(chatString(data["desktop_inference_token"]))
	if token == "" {
		return &providerHTTPError{status: 502, message: "activities/summary 没有返回 desktop_inference_token"}
	}
	st.InferenceToken = token
	st.InferenceExpiresAt = phanthyJWTExp(token)
	if st.InferenceExpiresAt <= 0 {
		st.InferenceExpiresAt = float64(time.Now().Unix()) + 150
	}
	if err := phanthyPersistAuth(accountsDir, uid, map[string]any{
		"inference_token": token, "inference_expires_at": st.InferenceExpiresAt,
		"inference_token_at": float64(time.Now().Unix()),
	}); err != nil && accountsDir != "" {
		log.Printf("phanthy inference token not persisted: %v", err)
	}
	return nil
}

func (g *gateway) phanthyTaskQuality(ctx context.Context, base string, st phanthyAuthState) error {
	sub := phanthyJWTSub(st.AccessToken)
	if sub == "" {
		return &providerHTTPError{status: 401, message: "Phanthy access_token 缺少 JWT sub"}
	}
	body, _ := json.Marshal(map[string]any{
		"schemaVersion": 1, "ruleset": "desktop-session-v1", "ownerKey": phanthyTaskQualityOwnerKey(sub),
		"product": "phanthy_work", "clientVersion": phanthyProfileClient, "clientPlatform": phanthyClientPlatform(),
		"installationId": st.InstallationID, "events": []any{}, "collectionGaps": 0,
	})
	status, raw, err := g.phanthyDo(ctx, http.MethodPost, base+"/api/phanthy_code/task_quality", map[string]string{
		"authorization": "Bearer " + st.AccessToken, "content-type": "application/json",
		"accept": "application/json", "user-agent": phanthyDataUA,
	}, body, 30*time.Second)
	if err != nil {
		return &providerHTTPError{status: 503, code: "task_quality_preflight_failed", message: "task_quality 预检失败"}
	}
	if status == 401 {
		return phanthyErrorFromResponse(status, raw)
	}
	if status < 200 || status >= 300 {
		_, msg := parseProviderError(raw)
		if msg == "" {
			msg = fmt.Sprintf("HTTP %d", status)
		}
		return &providerHTTPError{status: 503, code: "task_quality_preflight_failed", message: "task_quality 预检失败：" + msg}
	}
	var data map[string]any
	if json.Unmarshal(raw, &data) != nil || data == nil || chatNumber(data["schemaVersion"]) != 1 {
		return &providerHTTPError{status: 502, code: "task_quality_ack_invalid", message: "task_quality 响应缺少 schemaVersion=1 / acknowledged"}
	}
	if _, ok := data["acknowledged"].([]any); !ok {
		return &providerHTTPError{status: 502, code: "task_quality_ack_invalid", message: "task_quality 响应缺少 schemaVersion=1 / acknowledged"}
	}
	return nil
}

func (g *gateway) phanthyPrepare(ctx context.Context, base, accountsDir, uid string, initial phanthyAuthState) (phanthyAuthState, error) {
	phanthyAuthMu.Lock()
	defer phanthyAuthMu.Unlock()
	st := initial
	if latest, ok := phanthyReloadState(accountsDir, uid); ok {
		st = latest
	}
	if !phanthyUsableSigning(st) || st.AccessToken == "" {
		return st, &providerHTTPError{status: 401, message: "Phanthy 签名凭据不完整"}
	}
	if err := g.phanthyEnsureAccess(ctx, base, accountsDir, uid, &st); err != nil {
		return st, err
	}
	if st.RegisteredAt == 0 {
		if err := g.phanthyRegisterDevice(ctx, base, accountsDir, uid, &st); err != nil {
			return st, err
		}
	}
	if st.InferenceToken == "" || st.InferenceExpiresAt <= float64(time.Now().Unix())+25 {
		if err := g.phanthyRenewInference(ctx, base, accountsDir, uid, &st); err != nil {
			return st, err
		}
	}
	if err := g.phanthyTaskQuality(ctx, base, st); err != nil {
		return st, err
	}
	return st, nil
}

func (g *gateway) phanthyForceRenewInference(ctx context.Context, base, accountsDir, uid string, initial phanthyAuthState) (phanthyAuthState, error) {
	phanthyAuthMu.Lock()
	defer phanthyAuthMu.Unlock()
	st := initial
	if latest, ok := phanthyReloadState(accountsDir, uid); ok {
		st = latest
	}
	if err := g.phanthyRenewInference(ctx, base, accountsDir, uid, &st); err != nil {
		return st, err
	}
	return st, nil
}

func (g *gateway) deepPhanthyProvider(w http.ResponseWriter, r *http.Request, account dispatch.Account, route string, body map[string]any, model string) (usage map[string]any, status int, err error) {
	if route != "chat" && route != "responses" && route != "messages" {
		return nil, 400, errProviderInput
	}
	stream, ok := body["stream"].(bool)
	if (!ok && body["stream"] != nil) || strings.TrimSpace(model) == "" {
		return nil, 400, errProviderInput
	}
	var policy *deepPolicy
	if g.deep != nil {
		policy = g.deep.policy.Load()
	}
	accountsDir := ""
	if policy != nil {
		accountsDir = policy.AccountsDir
	}
	responsePlan := providerObject{"response_meta": body, "include_usage": chatMap(body["stream_options"])["include_usage"]}
	generic, err := providerChatBodyPlanForDir("phanthy", route, model, accountsDir, body, responsePlan)
	if err != nil {
		return nil, 400, err
	}
	payload, err := phanthyAnthropicBody(generic, model, accountsDir)
	if err != nil {
		return nil, 400, err
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return nil, 400, errProviderInput
	}
	ctx, cancel := context.WithCancelCause(r.Context())
	defer cancel(nil)
	ctx, ok = withUpstreamProxy(ctx, account.Proxy)
	if !ok {
		return nil, 502, errors.New("invalid provider proxy")
	}
	base := phanthyBaseURL(account.URL)
	st := phanthyAuthFromSigning(account.Signing)
	st.AccessToken = phanthyBearerToken(account.Headers)
	st, err = g.phanthyPrepare(ctx, base, accountsDir, account.UID, st)
	if err != nil {
		return nil, phanthyStatusFor(err), err
	}
	headerTimeout := time.Duration(defaultHeaderTimeoutSeconds) * time.Second
	idleTimeout := time.Duration(defaultIdleTimeoutSeconds) * time.Second
	bodyTimeout := time.Duration(defaultBodyTimeoutSeconds) * time.Second
	if policy != nil {
		if policy.Upstream.HeaderSeconds > 0 {
			headerTimeout = time.Duration(policy.Upstream.HeaderSeconds * float64(time.Second))
		}
		if policy.Upstream.IdleSeconds > 0 {
			idleTimeout = time.Duration(policy.Upstream.IdleSeconds * float64(time.Second))
		}
		if policy.Upstream.BodySeconds > 0 {
			bodyTimeout = time.Duration(policy.Upstream.BodySeconds * float64(time.Second))
		}
	}
	sessionID := phanthySessionID(account.UID, requestSession(r, body))
	var res *http.Response
	for attempt := 0; attempt < 2; attempt++ {
		headers, herr := phanthyProofHeaders(st, raw, sessionID)
		if herr != nil {
			return nil, 401, &providerHTTPError{status: 401, message: "Phanthy proof signing failed"}
		}
		req, rerr := http.NewRequestWithContext(ctx, http.MethodPost, account.URL, bytes.NewReader(raw))
		if rerr != nil || req.URL.Hostname() == "" || req.URL.User != nil || (req.URL.Scheme != "https" && req.URL.Scheme != "http") {
			return nil, 502, errors.New("invalid provider endpoint")
		}
		req.GetBody = nil
		for k, v := range headers {
			req.Header.Set(k, v)
		}
		req.Header.Set("Accept-Encoding", "identity")
		timer := time.AfterFunc(headerTimeout, func() { cancel(errHeader) })
		headerStarted := time.Now()
		res, err = g.upstream.RoundTrip(g.trace(req))
		timer.Stop()
		if err == nil && g.deep != nil && g.deep.pool != nil && account.UID != "" {
			switch res.StatusCode {
			case http.StatusOK:
				g.deep.pool.ObserveHeaders(account.UID, time.Since(headerStarted))
			case http.StatusTooManyRequests:
				if delay := upstreamRetryAfter(res.Header.Get("Retry-After"), time.Now()); delay > 0 {
					g.deep.pool.RetryAfter(account.UID, model, delay)
				}
			}
		}
		if err != nil {
			if ctx.Err() != nil {
				return nil, providerTimeoutStatus(ctx), errors.New("provider request interrupted")
			}
			return nil, 502, errors.New("provider transport failed")
		}
		if res.StatusCode == http.StatusOK {
			break
		}
		errTimer := time.AfterFunc(3*time.Second, func() { res.Body.Close() })
		rawErr, _ := io.ReadAll(io.LimitReader(res.Body, 64<<10))
		errTimer.Stop()
		res.Body.Close()
		if attempt == 0 && res.StatusCode == http.StatusForbidden && bytes.Contains(rawErr, []byte("request_not_authorized")) {
			st, err = g.phanthyForceRenewInference(ctx, base, accountsDir, account.UID, st)
			if err != nil {
				return nil, phanthyStatusFor(err), err
			}
			continue
		}
		log.Printf("Go provider phanthy HTTP %d (uid=%s model=%s)", res.StatusCode, account.UID, model)
		return nil, res.StatusCode, phanthyErrorFromResponse(res.StatusCode, rawErr)
	}
	if res == nil || res.StatusCode != http.StatusOK {
		return nil, 502, errors.New("provider response unavailable")
	}
	defer res.Body.Close()
	var src io.Reader = idleReader{res.Body, idleTimeout, cancel}
	if !stream {
		deadline := time.AfterFunc(bodyTimeout, func() { cancel(errBody) })
		defer deadline.Stop()
		src = io.LimitReader(src, 32<<20)
	}
	started := false
	sw := streamWriter{w}
	contentType := "application/json; charset=utf-8"
	if stream {
		contentType = "text/event-stream; charset=utf-8"
	}
	send := func(data []byte) error {
		if !started {
			if stream {
				w.Header().Set("Cache-Control", "no-cache")
				w.Header().Set("X-Accel-Buffering", "no")
			}
			w.Header().Set("Content-Type", contentType)
			started = true
			sw.WriteHeader(http.StatusOK)
		}
		n, writeErr := sw.Write(data)
		if writeErr != nil {
			return errClient
		}
		if n != len(data) {
			return io.ErrShortWrite
		}
		if stream {
			if flushErr := sw.FlushError(); flushErr != nil && !errors.Is(flushErr, http.ErrNotSupported) {
				return errClient
			}
		}
		return nil
	}
	redact, _ := r.Context().Value(redactCtxKey{}).(*redactSession)
	plan := nativePlan{RouteKind: route, Model: model, EchoModel: model, Stream: stream, Plan: responsePlan, Redact: redact}
	input := newProviderStream(src, "phanthy", res.Header.Get("Content-Type"))
	result, translateErr := translateNative(plan, input, send)
	final, usage, err := result.Final, input.usage, translateErr
	status = input.status
	if err == nil && ctx.Err() == nil {
		if holder, ok := w.(interface{ ProviderFinal([]byte, string) }); ok {
			holder.ProviderFinal(final, contentType)
			return usage, http.StatusOK, nil
		}
		err = send(final)
	} else if err == nil {
		err = errors.New("provider request interrupted")
	}
	if started {
		return usage, http.StatusOK, err
	}
	if ctx.Err() != nil {
		return usage, providerTimeoutStatus(ctx), errors.New("provider read interrupted")
	}
	return usage, status, err
}
