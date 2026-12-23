package main

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

type diskCredential struct {
	file                                      fileStamp
	UID, Realm, AccessToken, Proxy, ProxySlot string
	Enabled                                   *bool
	AccountBanned, TokenExpired               bool
	RefreshRevoked                            bool
	LastAuthError                             string
	ExpiresAt                                 json.RawMessage
	RestrictedUntil                           float64
	CooldownUntil                             float64
	CooldownUntilSnake                        float64 `json:"cooldown_until"`
	Weight                                    int
	DisabledModels                            []string
	DisabledModelsSnake                       []string `json:"disabled_models"`
	ModelCaps                                 map[string]struct {
		Reset  float64
		Tokens int64
	}
	UserID             string `json:"user_id"`
	CloudToken         string `json:"cloud_dragon_token"`
	AccessKey          string `json:"access_key_id"`
	SecretKey          string `json:"secret_access_key"`
	Expiration         string
	RaccoonToken       string          `json:"access_token"`
	RaccoonExpires     json.RawMessage `json:"expires_at"`
	LLMToken           string          `json:"llm_token"`
	SnakeProxySlot     string          `json:"proxy_slot"`
	ClientDeviceID     string          `json:"client_device_id"`
	Capped             bool            `json:"session_capped"`
	Disabled           bool            `json:"disabled"`
	ManualDisabled     bool            `json:"manual_disabled"`
	RefreshToken       string          `json:"refresh_token"`
	PhanthyScope       string          `json:"account_scope"`
	IdentitySeed       string          `json:"identity_seed"`
	DeviceSeed         string          `json:"device_seed"`
	InferenceSeed      string          `json:"inference_seed"`
	IdentityPublic     string          `json:"identity_public"`
	DevicePublic       string          `json:"device_public"`
	InferencePublic    string          `json:"inference_public"`
	InstallationID     string          `json:"installation_id"`
	RegisteredAt       float64         `json:"registered_at"`
	InferenceToken     string          `json:"inference_token"`
	InferenceExpiresAt float64         `json:"inference_expires_at"`
}

func readCredentials(dir, provider string) map[string]diskCredential {
	if !localDirectory(dir) {
		return nil
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	out := make(map[string]diskCredential)
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasSuffix(name, ".json") {
			continue
		}
		switch name {
		case "settings.json", "active_realm.json", "model_windows.json", "quota_scan.json", "state.json", "provider-catalog.json":
			continue
		}
		if provider == "codearts" && !strings.HasPrefix(name, "codearts-") {
			continue
		}
		path := filepath.Join(dir, name)
		raw, ok := localRead(path)
		var d diskCredential
		if !ok || !utf8.Valid(raw) || !unambiguousJSON(raw) || json.Unmarshal(raw, &d) != nil {
			continue
		}
		d.file = fileStamp{path, sha256.Sum256(raw)}
		switch provider {
		case "codearts":
			d.UID = d.UserID
		case "raccoon":
			if d.RaccoonToken == "" {
				d.RaccoonToken = d.AccessToken
			}
		case "quwork":
			// QuWork 的 access_token 只用于账号接口/续期；聊天 Bearer 是
			// llm_token。两者在账号文件里是不同字段，不能混用。
			if d.AccessToken == "" {
				d.AccessToken = strings.TrimPrefix(d.RaccoonToken, "Bearer ")
			}
			if len(d.ExpiresAt) == 0 {
				d.ExpiresAt = d.RaccoonExpires
			}
			if d.ProxySlot == "" {
				d.ProxySlot = d.SnakeProxySlot
			}
		case "phanthy":
			if d.AccessToken == "" {
				d.AccessToken = strings.TrimPrefix(d.RaccoonToken, "Bearer ")
			}
			if len(d.ExpiresAt) == 0 {
				d.ExpiresAt = d.RaccoonExpires
			}
			if d.UID == "" {
				d.UID = d.PhanthyScope
			}
		default:
			if d.UID == "" {
				if staticKey(d.AccessToken) {
					part, _, _ := strings.Cut(d.AccessToken[3:], ".")
					d.UID = "apikey-" + part
				} else {
					d.UID, _ = tokenClaims(d.AccessToken)
				}
			}
		}
		if d.CooldownUntilSnake > d.CooldownUntil {
			d.CooldownUntil = d.CooldownUntilSnake
		}
		if len(d.DisabledModelsSnake) > 0 {
			d.DisabledModels = append(d.DisabledModels, d.DisabledModelsSnake...)
		}
		d.UID = strings.TrimSpace(d.UID)
		if d.UID == "" {
			continue
		}
		if _, duplicate := out[d.UID]; duplicate {
			out[d.UID] = diskCredential{}
			continue
		}
		out[d.UID] = d
	}
	return out
}

func staticKey(token string) bool {
	return strings.HasPrefix(token, "ck_") || strings.HasPrefix(token, "pt_")
}

func tokenClaims(token string) (string, int64) {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return "", 0
	}
	data, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(parts[1], "="))
	var claims struct {
		Sub string
		Exp json.RawMessage
	}
	if err != nil || json.Unmarshal(data, &claims) != nil {
		return "", 0
	}
	return claims.Sub, localEpoch(claims.Exp)
}

func localEpoch(value json.RawMessage) int64 {
	if len(value) == 0 {
		return 0
	}
	n, err := strconv.ParseFloat(strings.Trim(string(value), "\""), 64)
	if err != nil || !(n >= 0 && n < 1e15) {
		return -1
	}
	if n > 1e11 {
		n /= 1000
	}
	return int64(n)
}

func matchCredential(h map[string]string, name, value string) bool {
	found := false
	for k, v := range h {
		if strings.EqualFold(k, name) {
			if found || v != value {
				return false
			}
			found = true
		}
	}
	return found
}

// The panel does not persist runtime flags on every save. Older records can
// also have refreshRevoked set for an ambiguous invalid_grant.
func (d diskCredential) explicitlyRevoked() bool {
	return d.RefreshRevoked && !staticKey(d.AccessToken) && refreshRevocationReason(d.LastAuthError) != ""
}

func (d diskCredential) bind(id accountSource, a dispatch.Account, p *deepPolicy, now int64) (credentialStamp, bool) {
	var empty credentialStamp
	if d.file.path == "" || d.AccountBanned || d.TokenExpired || d.Enabled != nil && !*d.Enabled || d.RestrictedUntil > float64(now) || d.CooldownUntil > float64(now) || d.Capped {
		return empty, false
	}
	if d.ProxySlot != "" && a.Proxy == "" || d.ProxySlot == "" && d.Proxy != "" && d.Proxy != a.Proxy {
		return empty, false
	}
	expires := localEpoch(d.ExpiresAt)
	token := d.AccessToken
	switch id.realm {
	case "codearts":
		exp, err := time.Parse(time.RFC3339, d.Expiration)
		if err != nil || d.CloudToken == "" || d.AccessKey == "" || d.SecretKey == "" || a.Signing["access_key_id"] != d.AccessKey || a.Signing["secret_access_key"] != d.SecretKey || a.Signing["security_token"] != d.CloudToken || !matchCredential(a.Headers, "x-auth-token", d.CloudToken) {
			return empty, false
		}
		expires = exp.Unix()
	case "raccoon":
		token = strings.TrimPrefix(d.RaccoonToken, "Bearer ")
		if len(d.RaccoonExpires) > 0 {
			expires = localEpoch(d.RaccoonExpires)
		}
	case "quwork":
		token = strings.TrimSpace(d.LLMToken)
		if token == "" || !matchCredential(a.Headers, "Authorization", "Bearer "+token) {
			return empty, false
		}
		// Python 的 chat 路径只要 llm_token 存在就直接使用，不因 access_token
		// 到期而停聊；因此这里也不把 access_token 的 expires_at 作为租约期限。
		expires = 0
	case "phanthy":
		token = strings.TrimSpace(d.AccessToken)
		if d.Disabled || d.ManualDisabled ||
			token == "" || !matchCredential(a.Headers, "Authorization", "Bearer "+token) ||
			!phanthyDiskSigningMatches(d, a.Signing) {
			return empty, false
		}
		// access/inference token 都由 Go provider 按需刷新，账号健康不看短命 token 的到期。
		expires = 0
	default:
		if d.explicitlyRevoked() || d.Realm != "" && d.Realm != id.realm || staticKey(token) && id.realm != "cn" {
			return empty, false
		}
		if media := p.Headers[id.uid]; len(media) > 0 && !matchCredential(media, "Authorization", "Bearer "+token) {
			return empty, false
		}
	}
	if id.realm != "codearts" && id.realm != "phanthy" {
		if token == "" || !matchCredential(a.Headers, "Authorization", "Bearer "+token) {
			return empty, false
		}
		// Never extend a disk expiry using JWT metadata. Issuance and signature
		// validation are the publisher's job; claims may only narrow this lease.
		if _, exp := tokenClaims(token); exp != 0 && (expires == 0 || exp < expires) {
			expires = exp
		}
	}
	if expires < 0 || a.Expires < 0 || expires == 0 && !staticKey(token) && id.realm != "quwork" && id.realm != "phanthy" {
		return empty, false
	}
	if a.Expires > 0 && (expires == 0 || a.Expires < expires) {
		expires = a.Expires
	}
	if expires != 0 && expires <= now {
		return empty, false
	}
	stamp := credentialStamp{file: d.file, until: expires, weight: d.Weight, denied: make(map[string]bool)}
	for _, m := range d.DisabledModels {
		stamp.denied[strings.ToLower(strings.TrimSpace(m))] = true
	}
	for m, cap := range d.ModelCaps {
		if cap.Reset > float64(now) {
			stamp.denied[strings.ToLower(m)] = true
		}
	}
	return stamp, true
}

type providerEntry struct {
	Name     string
	Disabled bool
	Manual   bool     `json:"manual_disabled"`
	Relogin  bool     `json:"needs_relogin"`
	Cool     float64  `json:"cool_until"`
	Models   []string `json:"disabled_models"`
	Weight   int
	// Keepalive refreshes CodeArts credit snapshots in state.json; skip 0-credit
	// accounts while the snapshot is fresh (< 6h) so stale snapshots don't hide accounts.
	CreditsRemain *float64 `json:"credits_remain"`
	CreditsAt     float64  `json:"credits_at"`
}
type providerState struct {
	file    fileStamp
	entries map[string]providerEntry
}

func readProviderState(dir string) providerState {
	path := filepath.Join(dir, "state.json")
	state := providerState{file: fileStamp{path: path}, entries: make(map[string]providerEntry)}
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return state
	}
	raw, ok := localRead(path)
	if !ok || !utf8.Valid(raw) || !unambiguousJSON(raw) {
		return providerState{}
	}
	var rows []providerEntry
	if json.Unmarshal(raw, &rows) == nil && rows != nil {
		state.file.sum = sha256.Sum256(raw)
		for _, row := range rows {
			if _, dup := state.entries[row.Name]; dup || row.Name == "" {
				return providerState{}
			}
			state.entries[row.Name] = row
		}
		return state
	}
	// QuWork 的 state.json 是 {"accounts": {uid: {...}}}；CodeArts/Raccoon
	// 是顶层数组。对象形状里 map key 就是账号 uid，补进 Name 复用同一套
	// 禁用/冷却/权重/模型限制判断。
	var doc struct {
		Accounts map[string]providerEntry `json:"accounts"`
	}
	if json.Unmarshal(raw, &doc) != nil || doc.Accounts == nil {
		return providerState{}
	}
	state.file.sum = sha256.Sum256(raw)
	for name, row := range doc.Accounts {
		if name == "" {
			return providerState{}
		}
		if _, dup := state.entries[name]; dup {
			return providerState{}
		}
		row.Name = name
		state.entries[name] = row
	}
	return state
}
func (s providerState) apply(f *credentialStamp, uid string, now int64) bool {
	row := s.entries[uid]
	if s.entries == nil || row.Disabled || row.Manual || row.Relogin || row.Cool > float64(now) {
		return false
	}
	if row.CreditsRemain != nil && *row.CreditsRemain <= 0 && row.CreditsAt >= float64(now-6*3600) {
		return false
	}
	for _, m := range row.Models {
		f.denied[strings.ToLower(m)] = true
	}
	f.state = s.file
	f.weight = row.Weight
	return true
}
