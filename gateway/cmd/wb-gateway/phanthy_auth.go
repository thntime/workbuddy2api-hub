package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"math/big"
	"runtime"
	"strconv"
	"strings"
	"time"
)

const (
	phanthyDataUA        = "Bun/1.3.14"
	phanthyInferenceUA   = "phanthy-codeo/0.2.21"
	phanthyClientID      = "phanthy-code-cli"
	phanthyClientVersion = "0.2.21"
	phanthyProfileClient = "2.56.1"
)

var phanthySPKIPrefix = []byte{0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00}

type phanthyAuthState struct {
	AccessToken        string
	RefreshToken       string
	AccessExpiresAt    float64
	IdentitySeed       string
	DeviceSeed         string
	InferenceSeed      string
	IdentityPublic     string
	DevicePublic       string
	InferencePublic    string
	InstallationID     string
	AccountScope       string
	RegisteredAt       float64
	InferenceToken     string
	InferenceExpiresAt float64
}

func phanthyFloatText(v float64) string {
	return strconv.FormatInt(int64(v), 10)
}

func phanthyParseFloat(s string) float64 {
	v, _ := strconv.ParseFloat(strings.TrimSpace(s), 64)
	return v
}

// signingMap 是 Python 发布给 Go 的不可变凭据投影；动态 token 也在里面，
// 所以要序列化到 policy 中，但绝不能打印或塞进传给上游的普通 header。
func (s phanthyAuthState) signingMap() map[string]string {
	return map[string]string{
		"identity_seed":        s.IdentitySeed,
		"device_seed":          s.DeviceSeed,
		"inference_seed":       s.InferenceSeed,
		"identity_public":      s.IdentityPublic,
		"device_public":        s.DevicePublic,
		"inference_public":     s.InferencePublic,
		"installation_id":      s.InstallationID,
		"account_scope":        s.AccountScope,
		"registered_at":        phanthyFloatText(s.RegisteredAt),
		"inference_token":      s.InferenceToken,
		"inference_expires_at": phanthyFloatText(s.InferenceExpiresAt),
		"access_expires_at":    phanthyFloatText(s.AccessExpiresAt),
		"refresh_token":        s.RefreshToken,
	}
}

func phanthyAuthFromSigning(m map[string]string) phanthyAuthState {
	return phanthyAuthState{
		RefreshToken:       m["refresh_token"],
		AccessExpiresAt:    phanthyParseFloat(m["access_expires_at"]),
		IdentitySeed:       m["identity_seed"],
		DeviceSeed:         m["device_seed"],
		InferenceSeed:      m["inference_seed"],
		IdentityPublic:     m["identity_public"],
		DevicePublic:       m["device_public"],
		InferencePublic:    m["inference_public"],
		InstallationID:     m["installation_id"],
		AccountScope:       m["account_scope"],
		RegisteredAt:       phanthyParseFloat(m["registered_at"]),
		InferenceToken:     m["inference_token"],
		InferenceExpiresAt: phanthyParseFloat(m["inference_expires_at"]),
	}
}

func phanthySigningFromDisk(d diskCredential) (map[string]string, bool) {
	s := phanthyAuthState{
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
	if !phanthyUsableSigning(s) {
		return nil, false
	}
	return s.signingMap(), true
}

func phanthyUsableSigning(s phanthyAuthState) bool {
	if strings.TrimSpace(s.IdentitySeed) == "" || strings.TrimSpace(s.DeviceSeed) == "" ||
		strings.TrimSpace(s.InferenceSeed) == "" || strings.TrimSpace(s.IdentityPublic) == "" ||
		strings.TrimSpace(s.DevicePublic) == "" || strings.TrimSpace(s.InferencePublic) == "" ||
		strings.TrimSpace(s.InstallationID) == "" || strings.TrimSpace(s.AccountScope) == "" {
		return false
	}
	seed, err := phanthyDecodeB64(s.IdentitySeed)
	if err != nil || len(seed) != ed25519.SeedSize {
		return false
	}
	return true
}

func phanthyDiskSigningMatches(d diskCredential, signing map[string]string) bool {
	want, ok := phanthySigningFromDisk(d)
	if !ok || len(want) != len(signing) {
		return false
	}
	for k, v := range want {
		if signing[k] != v {
			return false
		}
	}
	return true
}

func phanthyB64(raw []byte) string {
	return base64.RawURLEncoding.EncodeToString(raw)
}

func phanthyDecodeB64(text string) ([]byte, error) {
	if text == "" {
		return []byte{}, nil
	}
	for _, r := range text {
		if !(r >= 'A' && r <= 'Z') && !(r >= 'a' && r <= 'z') && !(r >= '0' && r <= '9') && r != '-' && r != '_' {
			return nil, errProviderReply
		}
	}
	return base64.RawURLEncoding.Strict().DecodeString(text)
}

func phanthySHA256B64(raw []byte) string {
	sum := sha256.Sum256(raw)
	return phanthyB64(sum[:])
}

func phanthySign(seedText string, message []byte) (string, error) {
	seed, err := phanthyDecodeB64(strings.TrimSpace(seedText))
	if err != nil || len(seed) != ed25519.SeedSize {
		return "", errProviderReply
	}
	priv := ed25519.NewKeyFromSeed(seed)
	return phanthyB64(ed25519.Sign(priv, message)), nil
}

func phanthyPublicFromSeed(seedText string) (ed25519.PublicKey, error) {
	seed, err := phanthyDecodeB64(strings.TrimSpace(seedText))
	if err != nil || len(seed) != ed25519.SeedSize {
		return nil, errProviderReply
	}
	return ed25519.NewKeyFromSeed(seed).Public().(ed25519.PublicKey), nil
}

func phanthySPKIFromRaw(raw ed25519.PublicKey) []byte {
	out := make([]byte, 0, len(phanthySPKIPrefix)+len(raw))
	out = append(out, phanthySPKIPrefix...)
	out = append(out, raw...)
	return out
}

func phanthyInstallationID(raw ed25519.PublicKey) string {
	sum := sha256.Sum256(raw)
	return "di_" + phanthyB64(sum[:])
}

func phanthyRandomB64(nBytes int) (string, error) {
	raw := make([]byte, nBytes)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	return phanthyB64(raw), nil
}

func phanthyNowMS() string { return strconv.FormatInt(time.Now().UnixMilli(), 10) }

func phanthyRequestID() (string, error) {
	raw := make([]byte, 16)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	raw[6] = (raw[6] & 0x0f) | 0x40
	raw[8] = (raw[8] & 0x3f) | 0x80
	h := hex.EncodeToString(raw)
	return h[0:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:32], nil
}

func phanthySessionID(uid, sessionKey string) string {
	sum := sha256.Sum256([]byte(uid + "\n" + sessionKey))
	n := new(big.Int).SetBytes(sum[:16])
	const alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
	out := make([]byte, 0, 30)
	out = append(out, "ses_"...)
	base := big.NewInt(int64(len(alphabet)))
	rem := new(big.Int)
	for i := 0; i < 26; i++ {
		n.QuoRem(n, base, rem)
		out = append(out, alphabet[rem.Int64()])
	}
	return string(out)
}

func phanthyJWTExp(token string) float64 {
	parts := strings.Split(token, ".")
	if len(parts) < 2 {
		return 0
	}
	raw, err := phanthyDecodeB64(strings.TrimRight(parts[1], "="))
	if err != nil {
		return 0
	}
	var claims map[string]any
	if json.Unmarshal(raw, &claims) != nil {
		return 0
	}
	if v, ok := claims["exp"].(float64); ok && v > 0 {
		return v
	}
	return 0
}

func phanthyJWTSub(token string) string {
	parts := strings.Split(token, ".")
	if len(parts) < 2 {
		return ""
	}
	raw, err := phanthyDecodeB64(strings.TrimRight(parts[1], "="))
	if err != nil {
		return ""
	}
	var claims map[string]any
	if json.Unmarshal(raw, &claims) != nil {
		return ""
	}
	return strings.TrimSpace(chatString(claims["sub"]))
}

func phanthyCLIDeviceHeader(now time.Time) string {
	platform := "linux"
	iface, loop := "eth0", "lo"
	if runtime.GOOS == "windows" {
		platform, iface, loop = "win32", "Ethernet", "Loopback Pseudo-Interface 1"
	} else if runtime.GOOS == "darwin" {
		platform, iface, loop = "darwin", "en0", "lo0"
	}
	payload := map[string]any{
		"version": 1, "collectedAt": now.UTC().Format("2006-01-02T15:04:05.000Z"), "cliVersion": phanthyClientVersion,
		"hostname": "DESKTOP-PHANTHY", "username": "user", "platform": platform, "arch": "x64", "osRelease": "10.0.22631",
		"ipCandidates": []string{"192.168.1.20", "192.168.1.0", "255.255.255.0", iface,
			"02:00:00:00:00:01", "127.0.0.1", "127.0.0.0", "127.0.0.1/8", "0.0.0.0", "192.168.1.1"},
		"networkInterfaces": []any{
			map[string]any{"name": iface, "address": "192.168.1.20", "family": "IPv4", "internal": false,
				"cidr": "192.168.1.20/24", "netmask": "255.255.255.0", "mac": "02:00:00:00:00:01"},
			map[string]any{"name": loop, "address": "127.0.0.1", "family": "IPv4", "internal": true,
				"cidr": "127.0.0.1/8", "netmask": "255.0.0.0", "mac": "00:00:00:00:00:00"},
		},
		"routes":         []string{"0.0.0.0 0.0.0.0 192.168.1.1 192.168.1.20"},
		"defaultGateway": "192.168.1.1",
	}
	raw, _ := json.Marshal(payload)
	return phanthyB64(raw)
}

func phanthyTaskQualityOwnerKey(sub string) string {
	material, _ := json.Marshal([]string{"task-quality", sub})
	sum := sha256.Sum256(material)
	return hex.EncodeToString(sum[:])
}

func phanthyClientPlatform() string {
	switch runtime.GOOS {
	case "windows":
		return "win32-x64"
	case "darwin":
		return "darwin-x64"
	default:
		return runtime.GOOS + "-x64"
	}
}

func phanthyPlatform() string {
	switch runtime.GOOS {
	case "windows":
		return "windows"
	case "darwin":
		return "macos"
	default:
		return "linux"
	}
}
