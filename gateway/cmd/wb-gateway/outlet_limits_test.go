package main

import (
	"errors"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
	"workbuddy2api-hub/wb-gateway/internal/ledger"
)

// 五作用域共用同一张限额表：三出口按 realm 覆盖 → global → 旧顶层字段取值。
func TestOutletLimitsParsedForAllThreeRealms(t *testing.T) {
	p := &deepPolicy{}
	raw := []byte(`{"stats_tz_beijing":true,"limits":{` +
		`"daily_token_limit":{"global":100,"codearts":5,"raccoon":7,"quwork":9},` +
		`"daily_credit_limit":{"global":10,"codearts":20},` +
		`"model_daily_token_limit":{"raccoon":30}}}`)
	if err := p.localLimits(raw); err != nil {
		t.Fatal(err)
	}
	want := map[string]dailyGuard{
		"intl":     {tokens: 100, credits: 10},
		"cn":       {tokens: 100, credits: 10},
		"codearts": {tokens: 5, credits: 20},
		"raccoon":  {tokens: 7, credits: 10, model: 30},
		"quwork":   {tokens: 9, credits: 10},
	}
	for realm, w := range want {
		if got := p.daily[realm]; got != w {
			t.Fatalf("realm %s: got %+v want %+v", realm, got, w)
		}
	}
	// 临期偏好不属于额度表，不能被当成每日限额解析。
	if err := p.localLimits([]byte(`{"limits":{"expiring_window_days":{"codearts":3}}}`)); err != nil {
		t.Fatal(err)
	}
}

func TestDailyAllowedOutletRealms(t *testing.T) {
	dir, usage := autoFiles(t)
	_ = dir
	if err := ledger.InitializeEmpty(usage); err != nil {
		t.Fatal(err)
	}
	d, err := openDeep(filepath.Join(usage, "ledger.sqlite3"), "test-day")
	if err != nil {
		t.Fatal(err)
	}
	defer d.store.Close()
	p := &deepPolicy{}
	if err := p.localLimits([]byte(`{"limits":{"daily_token_limit":{"global":100,"codearts":5}}}`)); err != nil {
		t.Fatal(err)
	}
	p.Since = 100
	accounts := []dispatch.Account{
		{UID: "ca", Realm: "codearts"},
		{UID: "cn-1", Realm: "cn"},
	}
	for i, row := range []map[string]any{
		{"at": 101, "account": "ca", "realm": "codearts", "model": "paid-model", "outcome": "completed", "status": 200, "key": "test", "credit": 2.0, "prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
		{"at": 102, "account": "ca", "realm": "codearts", "model": "free-model", "outcome": "completed", "status": 200, "key": "test", "credit": 2.0, "prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
	} {
		id := "rid-outlet-" + string(rune('a'+i))
		if err := d.store.Begin(id); err != nil {
			t.Fatal(err)
		}
		if err := d.store.Commit(id, row); err != nil {
			t.Fatal(err)
		}
	}
	// 每日 Token 达线：CodeArts 账号被剔出候选，其他出口不受影响。
	allowed, err := d.dailyAllowed(p, accounts, "paid-model")
	if err != nil || len(allowed) != 1 || allowed[0].UID != "cn-1" {
		t.Fatalf("codearts token cap: %v %v", allowed, err)
	}
	// 每日积分达线：无标价按付费，免费模型只有目录标 x0 的才放行。
	p.daily = map[string]dailyGuard{"codearts": {credits: 1}}
	allowed, err = d.dailyAllowed(p, accounts, "paid-model")
	if err != nil || len(allowed) != 1 || allowed[0].UID != "cn-1" {
		t.Fatalf("codearts paid model not blocked by credit cap: %v %v", allowed, err)
	}
	p.FreeModelsByRealm = map[string][]string{"codearts": {"free-model"}}
	allowed, err = d.dailyAllowed(p, accounts, "free-model")
	if err != nil || len(allowed) != 2 {
		t.Fatalf("codearts free model should be exempt from credit cap: %v %v", allowed, err)
	}
	// QuWork 没有标价：即使模型名恰好是 WorkBuddy 的默认免费名，也按付费。
	if isFreeModelPolicyRealm(p, "hy4flash-free", "quwork") {
		t.Fatal("quwork has no unpriced/free catalog model")
	}
	p.daily = map[string]dailyGuard{"quwork": {credits: 1}}
	if isFreeModelPolicyRealm(p, "free-model", "quwork") {
		t.Fatal("quwork model treated as free")
	}
	// 每日 Token 达线时免费模型也一起挡（和主池一致）。
	p.daily = map[string]dailyGuard{"codearts": {tokens: 5}}
	allowed, err = d.dailyAllowed(p, accounts, "free-model")
	if err != nil || len(allowed) != 1 || allowed[0].UID != "cn-1" {
		t.Fatalf("codearts token cap must apply to free models: %v %v", allowed, err)
	}
}

func TestProviderReserveGuardFromStateCredits(t *testing.T) {
	dir, cfg := diskProviderFixture(t)
	now := time.Now().Unix()
	saveAuthority(t, filepath.Join(dir, "codearts", "state.json"), []any{map[string]any{
		"name": "ca", "credits_remain": 5.0, "credits_at": float64(now),
	}})
	saveAuthority(t, filepath.Join(dir, "raccoon", "state.json"), []any{map[string]any{
		"name": "rc", "credits_remain": 50.0, "credits_at": float64(now),
	}})
	cfg["limits"] = map[string]any{"reserve_credits": map[string]any{"global": 10, "raccoon": 30}}
	_, rows := outletPolicyForTest(t, dir, cfg)
	ca, rc := rows["ca"], rows["rc"]
	if ca.Guard == nil || ca.Guard.Reserve != 10 || ca.Guard.Remain == nil || *ca.Guard.Remain != 5 {
		t.Fatalf("codearts provider guard: %+v", ca.Guard)
	}
	if rc.Guard == nil || rc.Guard.Reserve != 30 || rc.Guard.Remain == nil || *rc.Guard.Remain != 50 {
		t.Fatalf("raccoon provider guard: %+v", rc.Guard)
	}
	// 三出口的保留积分是整号护栏（免费模型同样暂停），与 Python 的 reserve_hit 一致。
	if dispatch.New().CreditReadyForModel(ca, "GLM-5.2", time.Now()) {
		t.Fatal("codearts account under reserve should not be ready")
	}
	if !dispatch.New().CreditReadyForModel(rc, "raccoon-8c4485", time.Now()) {
		t.Fatal("raccoon account above reserve should be ready")
	}
	// 余额未知 → 不挂 Guard、不拦。
	saveAuthority(t, filepath.Join(dir, "codearts", "state.json"), []any{map[string]any{"name": "ca"}})
	_, rows = outletPolicyForTest(t, dir, cfg)
	if rows["ca"].Guard != nil {
		t.Fatal("unknown credits must not block the provider account")
	}
	// 清零：没有保留线时不挂 Guard，已有 Guard 的号立即可用。
	cfg["limits"] = map[string]any{"reserve_credits": map[string]any{"global": 0, "raccoon": 0}}
	_, rows = outletPolicyForTest(t, dir, cfg)
	if rows["rc"].Guard != nil {
		t.Fatal("reserve 0 should clear the provider guard")
	}
}

func TestProviderReserveCreditsOverride(t *testing.T) {
	dir, cfg := diskProviderFixture(t)
	now := time.Now().Unix()
	saveAuthority(t, filepath.Join(dir, "codearts", "state.json"), []any{map[string]any{
		"name": "ca", "credits_remain": 5.0, "credits_at": float64(now), "reserve_credits": 3.0,
	}})
	saveAuthority(t, filepath.Join(dir, "raccoon", "state.json"), []any{map[string]any{
		"name": "rc", "credits_remain": 50.0, "credits_at": float64(now), "reserve_credits": 100.0,
	}})
	cfg["limits"] = map[string]any{"reserve_credits": map[string]any{"global": 10, "codearts": 20, "raccoon": 30}}
	_, rows := outletPolicyForTest(t, dir, cfg)
	ca, rc := rows["ca"], rows["rc"]
	if ca.Guard == nil || ca.Guard.Reserve != 3 {
		t.Fatalf("codearts per-account override should win: %+v", ca.Guard)
	}
	if rc.Guard == nil || rc.Guard.Reserve != 100 {
		t.Fatalf("raccoon per-account override should win: %+v", rc.Guard)
	}
	// 显式 0 关闭导出值，即便设置里仍启用保留线。
	saveAuthority(t, filepath.Join(dir, "codearts", "state.json"), []any{map[string]any{
		"name": "ca", "credits_remain": 5.0, "credits_at": float64(now), "reserve_credits": 0.0,
	}})
	_, rows = outletPolicyForTest(t, dir, cfg)
	if rows["ca"].Guard != nil {
		t.Fatalf("explicit zero override should clear the provider guard: %+v", rows["ca"].Guard)
	}
	// 留空（缺省）回落出口设置。
	saveAuthority(t, filepath.Join(dir, "codearts", "state.json"), []any{map[string]any{
		"name": "ca", "credits_remain": 5.0, "credits_at": float64(now),
	}})
	_, rows = outletPolicyForTest(t, dir, cfg)
	if rows["ca"].Guard == nil || rows["ca"].Guard.Reserve != 20 {
		t.Fatalf("blank override should inherit outlet reserve 20: %+v", rows["ca"].Guard)
	}
}

func TestProviderFreeModelsComeFromCatalogCredits(t *testing.T) {
	dir, cfg := diskProviderFixture(t)
	cat := map[string]any{
		"version": 1,
		"accounts": map[string]any{
			"ca": map[string]any{"fetched_at": time.Now().UnixMilli(), "models": []any{"GLM-5.2", "GLM-4.7"}},
		},
		"metadata": map[string]any{
			"glm-5.2": map[string]any{"credits": "x0.00"},
			"glm-4.7": map[string]any{"credits": "x1"},
		},
	}
	saveAuthority(t, filepath.Join(dir, "codearts", diskProviderCatalogFile), cat)
	p, _ := diskProviderPolicy(t, dir, cfg)
	if got := p.FreeModelsByRealm["codearts"]; !slices.Equal(got, []string{"glm-5.2"}) {
		t.Fatalf("codearts free models from catalog credits: %v", got)
	}
	if !isFreeModelPolicyRealm(p, "GLM-5.2", "codearts") || isFreeModelPolicyRealm(p, "GLM-4.7", "codearts") {
		t.Fatal("codearts free/payed model policy")
	}
	if _, ok := p.FreeModelsByRealm["quwork"]; ok || isFreeModelPolicyRealm(p, "any", "quwork") {
		t.Fatal("quwork must not get free models without price labels")
	}
}

func outletPolicyForTest(t *testing.T, dir string, cfg map[string]any) (*deepPolicy, map[string]dispatch.Account) {
	t.Helper()
	saveAuthority(t, filepath.Join(dir, "settings.json"), cfg)
	p, err := readDiskPolicy(dir)
	if err != nil {
		var stage diskCheckFailure
		if errors.As(err, &stage) {
			t.Fatalf("policy stage: %s", string(stage))
		}
		t.Fatal(err)
	}
	rows := map[string]dispatch.Account{}
	for _, a := range p.Accounts {
		rows[a.UID] = a
	}
	return p, rows
}
