package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

const (
	maxModelFallbackHops    = 3
	maxModelFallbackChains  = 100
	maxModelFallbackTargets = 8
	freeCapEarlyMarginMax   = 1000
	limitWindowSeconds      = 24 * 3600
)

// v2.9.4 起上游在 routingPolicy 里定义了同名的 model_fallback 配置
// (modelFallbackConfig)，由 diskRouting 负责解析。两套字段同名会互相遮蔽
// （deepPolicy 的直接字段优先于内嵌 routingPolicy），导致上游 429 降级
// 看不到配置。这里改成类型别名并删掉 deepPolicy 的重复字段，统一走
// routingPolicy.ModelFallback；本地 normalizeModelFallback 仍负责最终清洗。
type modelFallbackPolicy = modelFallbackConfig

type modelCapState struct {
	Reset  float64
	Tokens int64
}

type pendingModelCap struct {
	UID, Model string
	At, Reset  float64
	Tokens     int64
}

var nonCallableModelAliases = map[string]bool{
	"auto": true, "auto-chat": true, "deep-model": true, "balanced-model": true,
	"fast-model": true, "primary-model": true, "default-model": true,
}

func isCallableModel(model string) bool {
	model = strings.TrimSpace(model)
	return model != "" && !nonCallableModelAliases[strings.ToLower(model)]
}

// normalizeModelFallback 对齐 backend/wb_model_fallback.py 的配置归一化：
// 去空白、过滤分类别名与自引用/重复项，兼容列表或逗号分隔字符串，并限制链大小。
func normalizeModelFallback(raw json.RawMessage) modelFallbackPolicy {
	var doc struct {
		Enabled   bool                       `json:"enabled"`
		AutoChain bool                       `json:"auto_chain"`
		Chains    map[string]json.RawMessage `json:"chains"`
	}
	if len(raw) == 0 || json.Unmarshal(raw, &doc) != nil {
		return modelFallbackPolicy{}
	}
	out := modelFallbackPolicy{Enabled: doc.Enabled, AutoChain: doc.AutoChain, Chains: map[string][]string{}}
	for key, val := range doc.Chains {
		src := strings.TrimSpace(key)
		if !isCallableModel(src) {
			continue
		}
		var targets []string
		if json.Unmarshal(val, &targets) != nil {
			var text string
			if json.Unmarshal(val, &text) != nil {
				continue
			}
			targets = strings.FieldsFunc(text, func(r rune) bool { return r == ',' || r == '，' })
		}
		seen := map[string]bool{strings.ToLower(src): true}
		var clean []string
		for _, item := range targets {
			item = strings.TrimSpace(item)
			if !isCallableModel(item) {
				continue
			}
			low := strings.ToLower(item)
			if seen[low] {
				continue
			}
			seen[low] = true
			clean = append(clean, item)
			if len(clean) >= maxModelFallbackTargets {
				break
			}
		}
		if len(clean) > 0 {
			out.Chains[src] = clean
		}
		if len(out.Chains) >= maxModelFallbackChains {
			break
		}
	}
	return out
}

func diskModelFallback(m diskFields) modelFallbackPolicy {
	raw, ok := m["model_fallback"]
	if !ok {
		return modelFallbackPolicy{}
	}
	return normalizeModelFallback(raw)
}

func diskFreeCapEarlyMarginM(m diskFields) int {
	raw, ok := m["free_cap_early_margin_m"]
	if !ok {
		return 0
	}
	var n int
	if json.Unmarshal(raw, &n) == nil {
		if n < 0 || n > freeCapEarlyMarginMax {
			return 0
		}
		return n
	}
	var f float64
	if json.Unmarshal(raw, &f) == nil && !math.IsNaN(f) && !math.IsInf(f, 0) &&
		f == math.Trunc(f) && f >= 0 && f <= freeCapEarlyMarginMax {
		return int(f)
	}
	var text string
	if json.Unmarshal(raw, &text) == nil {
		if v, err := strconv.Atoi(strings.TrimSpace(text)); err == nil && v >= 0 && v <= freeCapEarlyMarginMax {
			return v
		}
	}
	return 0
}

// isFreeCapModel 是 wb_accounts.FREE_CAP_MODELS 的 Go 镜像。上限联动只认
// 这些模型；未知模型 fail closed，不会写入持久化 modelCaps。
func isFreeCapModel(realm, model string) bool {
	switch realm {
	case "intl":
		switch model {
		case "hy4-preview-f", "hy3", "deepseek-v4.1-flash", "deepseek-v4.1-flash-sg":
			return true
		}
	case "cn":
		return model == "hy4-preview-f" || model == "hy3"
	}
	return false
}

// hydrateQuotaPolicy 在策略来自 Python snapshot（不含本轮新字段）时，从同一
// settings 文件补齐两个配置，并从账号文件读取已有 modelCaps.tokens 样本。
// diskSettings 构造的策略已有配置值，会跳过这次读取。
func hydrateQuotaPolicy(p *deepPolicy) {
	if p == nil {
		return
	}
	if !p.ModelFallback.Enabled && len(p.ModelFallback.Chains) == 0 && p.FreeCapEarlyMarginM == 0 && p.Settings != "" {
		if raw, ok := localRead(p.Settings); ok {
			raw = bytes.TrimPrefix(raw, []byte{0xef, 0xbb, 0xbf})
			var m diskFields
			if json.Unmarshal(raw, &m) == nil {
				p.ModelFallback = diskModelFallback(m)
				p.FreeCapEarlyMarginM = diskFreeCapEarlyMarginM(m)
			}
		}
	}
	if p.ModelCaps == nil && p.AccountsDir != "" {
		p.ModelCaps = loadModelCapsFromDisk(p.AccountsDir, p.Accounts)
	}
}

func loadModelCapsFromDisk(dir string, accounts []dispatch.Account) map[string]map[string]modelCapState {
	docs := readCredentials(dir, "")
	if len(docs) == 0 {
		return nil
	}
	out := map[string]map[string]modelCapState{}
	for _, account := range accounts {
		doc, ok := docs[account.UID]
		if !ok {
			continue
		}
		for model, cap := range doc.ModelCaps {
			if cap.Reset <= 0 || cap.Tokens <= 0 || !isFreeCapModel(account.Realm, model) {
				continue
			}
			if out[account.UID] == nil {
				out[account.UID] = map[string]modelCapState{}
			}
			out[account.UID][model] = modelCapState{Reset: cap.Reset, Tokens: cap.Tokens}
		}
	}
	if len(out) == 0 {
		return nil
	}
	return out
}

func fallbackTargets(p *deepPolicy, current string) []string {
	if p == nil || !p.ModelFallback.Enabled {
		return nil
	}
	if targets, ok := p.ModelFallback.Chains[current]; ok {
		return targets
	}
	for key, targets := range p.ModelFallback.Chains {
		if strings.EqualFold(strings.TrimSpace(key), current) {
			return targets
		}
	}
	return nil
}

func fallbackAccountServes(account dispatch.Account, model string) bool {
	if !account.Enabled || account.Expires > 0 && account.Expires <= time.Now().Unix() {
		return false
	}
	return account.AllowsModel(model)
}

func (d *deepEngine) modelAvailableForFallback(accounts []dispatch.Account, key dispatch.Key, realm, candidate, resolved string) bool {
	if !key.AllowsModel(candidate) && !key.AllowsModel(resolved) {
		return false
	}
	eligible := make([]dispatch.Account, 0, len(accounts))
	for _, account := range accounts {
		if account.Realm == realm && key.AllowsAccount(account.UID) && fallbackAccountServes(account, resolved) {
			eligible = append(eligible, account)
		}
	}
	if len(eligible) == 0 {
		return false
	}
	if d == nil || d.pool == nil {
		return true
	}
	return d.pool.AnyNotCoolingForModel(eligible, resolved)
}

func resolvedFallbackModel(p *deepPolicy, candidate, realm string) string {
	resolved := routeModel(p, candidate, realm)
	if realm == "intl" {
		if target := p.IntlModels[strings.ToLower(resolved)]; target != "" {
			resolved = target
		}
	}
	return resolved
}

func (d *deepEngine) pickFallbackModel(p *deepPolicy, key dispatch.Key, accounts []dispatch.Account, realm, current, requested string, hops int, visited map[string]bool) string {
	if p == nil || !p.ModelFallback.Enabled || hops >= maxModelFallbackHops {
		return ""
	}
	targets := fallbackTargets(p, current)
	if len(targets) == 0 && hops == 0 && requested != "" && requested != current {
		targets = fallbackTargets(p, requested)
	}
	for _, candidate := range targets {
		resolved := resolvedFallbackModel(p, candidate, realm)
		logical := routeModel(p, candidate, realm)
		if !isCallableModel(logical) || !isCallableModel(resolved) {
			continue
		}
		if visited[strings.ToLower(candidate)] || visited[strings.ToLower(resolved)] {
			continue
		}
		if !d.modelAvailableForFallback(accounts, key, realm, candidate, resolved) {
			continue
		}
		if key.AllowsModel(resolved) {
			return resolved
		}
		// 只允许候选原名时返回逻辑名，让下一次 load() 像普通请求一样再应用
		// UnifiedModels / IntlModels；否则下一次准入会拿 resolved 再查一次白名单。
		return logical
	}
	return ""
}

func (d *deepEngine) earlySwitchTarget(p *deepPolicy, key dispatch.Key, account dispatch.Account, model, requested string, hops int, visited map[string]bool) string {
	if p == nil || p.FreeCapEarlyMarginM <= 0 || !p.ModelFallback.Enabled || hops >= maxModelFallbackHops {
		return ""
	}
	if !isFreeCapModel(account.Realm, model) {
		return ""
	}
	cap, ok := p.ModelCaps[account.UID][model]
	if !ok || cap.Reset <= 0 || cap.Tokens <= 0 {
		return ""
	}
	now := float64(time.Now().UnixNano()) / 1e9
	// 检测样本只对紧随其 reset 的一个 24 小时窗口有效；过期后停用旧
	// Tokens，等该账号×模型下一次真实 6004 重学，避免上限变化后永久沿旧值。
	if cap.Reset > now || now >= cap.Reset+limitWindowSeconds {
		return ""
	}
	threshold := cap.Tokens - int64(p.FreeCapEarlyMarginM)*1_000_000
	if threshold <= 0 {
		return ""
	}
	since := cap.Reset
	if floor := now - limitWindowSeconds; since < floor {
		since = floor
	}
	used, err := d.store.AccountModelTokens(account.UID, model, since)
	if err != nil || used < threshold {
		return ""
	}
	target := d.pickFallbackModel(p, key, []dispatch.Account{account}, account.Realm, model, requested, hops, visited)
	if target == "" || !fallbackAccountServes(account, target) {
		return ""
	}
	// This switch happens while the lease belongs to the free-model request.
	// Recheck the target against the same credit guard that admission would
	// use; otherwise a reserve-blocked account could spend paid credits here.
	if !d.pool.CreditReadyForModel(account, target, time.Now()) {
		return ""
	}
	return target
}

func (d *deepEngine) queueModelCap(account dispatch.Account, model string, reset, at float64, pending *[]pendingModelCap) {
	if reset <= 0 || !isFreeCapModel(account.Realm, model) {
		return
	}
	start := reset - limitWindowSeconds
	if start < 0 {
		start = 0
	}
	tokens, err := d.store.AccountModelTokens(account.UID, model, start)
	if err != nil {
		log.Printf("Go model cap sample unavailable")
		return
	}
	*pending = append(*pending, pendingModelCap{UID: account.UID, Model: model, At: at, Reset: reset, Tokens: tokens})
}

func (d *deepEngine) flushModelCaps(dir string, pending []pendingModelCap) {
	for _, cap := range pending {
		if err := persistModelCap(dir, cap); err != nil {
			log.Printf("Go model cap persistence failed")
		}
	}
}

func persistModelCap(dir string, cap pendingModelCap) error {
	if dir == "" || cap.UID == "" || cap.Model == "" || cap.Reset <= 0 {
		return errors.New("invalid model cap")
	}
	if !localDirectory(dir) {
		return errors.New("invalid account directory")
	}
	digest := sha256.Sum256([]byte(cap.UID))
	lockPath := filepath.Join(dir, ".wb-refresh-"+hex.EncodeToString(digest[:])+".lock")
	release, err := openDiskGatewayLock(lockPath)
	if err != nil {
		return err
	}
	defer release()

	id := readCredentials(dir, "")[cap.UID]
	if id.file.path == "" {
		return errors.New("account file not found")
	}
	raw, ok := localRead(id.file.path)
	if !ok || sha256.Sum256(raw) != id.file.sum {
		return errors.New("account file changed")
	}
	var doc map[string]json.RawMessage
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return errors.New("invalid account document")
	}
	caps := map[string]json.RawMessage{}
	if rawCaps, ok := doc["modelCaps"]; ok && len(rawCaps) > 0 {
		if json.Unmarshal(rawCaps, &caps) != nil {
			return errors.New("invalid modelCaps")
		}
	}
	if caps == nil {
		caps = map[string]json.RawMessage{}
	}
	entry := map[string]json.RawMessage{}
	if rawEntry, ok := caps[cap.Model]; ok && len(rawEntry) > 0 {
		if json.Unmarshal(rawEntry, &entry) != nil {
			return errors.New("invalid modelCaps entry")
		}
	}
	if entry == nil {
		entry = map[string]json.RawMessage{}
	}
	entry["at"], _ = json.Marshal(cap.At)
	entry["reset"], _ = json.Marshal(cap.Reset)
	if cap.Tokens > 0 {
		entry["tokens"], _ = json.Marshal(cap.Tokens)
	} else {
		delete(entry, "tokens")
	}
	encodedEntry, err := json.Marshal(entry)
	if err != nil {
		return err
	}
	caps[cap.Model] = encodedEntry
	encodedCaps, err := json.Marshal(caps)
	if err != nil {
		return err
	}
	doc["modelCaps"] = encodedCaps
	data, err := json.MarshalIndent(doc, "", "  ")
	if err != nil || len(data) >= 16<<20 {
		return errors.New("account document too large")
	}
	data = append(data, '\n')
	if !id.file.current() {
		return errors.New("account file changed")
	}
	tmp, err := os.CreateTemp(dir, ".wb-cap-*.tmp")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err = tmp.Write(data); err == nil {
		err = tmp.Sync()
	}
	written, statErr := tmp.Stat()
	if closeErr := tmp.Close(); err != nil || closeErr != nil || statErr != nil {
		return errors.New("account write failed")
	}
	if !id.file.current() {
		return errors.New("account file changed")
	}
	st, err := os.Lstat(tmp.Name())
	if err != nil || !st.Mode().IsRegular() || !os.SameFile(written, st) {
		return errors.New("account temp file changed")
	}
	if err := os.Rename(tmp.Name(), id.file.path); err != nil {
		return err
	}
	if parent, err := os.Open(dir); err == nil {
		parent.Sync()
		parent.Close()
	}
	return nil
}

var (
	resetKeywordRE = regexp.MustCompile(`(?i)(?:reset at|将在)[ \t\r\n]*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})`)
	resetUTCRE     = regexp.MustCompile(`(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})[ \t]*UTC[+-][0-9]{1,2}`)
	resetZoneRE    = regexp.MustCompile(`UTC([+-][0-9]{1,2})(?::?([0-9]{2}))?`)
)

func parseRateLimitReset(detail []byte) float64 {
	if len(detail) == 0 {
		return 0
	}
	text := string(detail)
	var stamp string
	if match := resetKeywordRE.FindStringSubmatch(text); match != nil {
		stamp = match[1]
	} else if match = resetUTCRE.FindStringSubmatch(text); match != nil {
		stamp = match[1]
	}
	if stamp == "" {
		return 0
	}
	stamp = strings.Replace(stamp, "T", " ", 1)
	base, err := time.ParseInLocation("2006-01-02 15:04:05", stamp, time.UTC)
	if err != nil {
		return 0
	}
	offset := 0
	if zone := resetZoneRE.FindStringSubmatch(text); zone != nil {
		hours, e := strconv.Atoi(zone[1])
		if e != nil {
			return 0
		}
		minutes := 0
		if zone[2] != "" {
			minutes, _ = strconv.Atoi(zone[2])
		}
		offset = hours * 3600
		if hours < 0 {
			offset -= minutes * 60
		} else {
			offset += minutes * 60
		}
	}
	reset := float64(base.Unix() - int64(offset))
	if reset <= float64(time.Now().Unix()) {
		return 0
	}
	return reset
}
