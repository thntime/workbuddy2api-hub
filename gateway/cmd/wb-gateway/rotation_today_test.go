package main

import (
	"context"
	"testing"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

func beijingEndOfTodaySoon(t *testing.T) time.Time {
	t.Helper()
	tz := time.FixedZone("UTC+8", 8*3600)
	for i := 0; i < 2; i++ {
		now := time.Now()
		cn := now.In(tz)
		end := time.Date(cn.Year(), cn.Month(), cn.Day(), 23, 59, 59, 0, tz)
		if end.Sub(now) > 2*time.Second {
			return end
		}
		time.Sleep(end.Sub(now) + time.Second)
	}
	t.Fatal("could not cross into a Beijing day with two seconds left")
	return time.Time{}
}

func TestDiskRotationTodayFirstWiringAndAcquire(t *testing.T) {
	for _, tc := range []struct {
		name       string
		enabled    bool
		wantToday  bool
		wantChoice string
	}{
		{"switch-on", true, true, "today"},
		{"switch-off", false, false, "plain"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			diskSettingsEnv(t)
			t.Setenv("WB_INTL_MODEL_ALIAS", "0")
			t.Setenv("WB_PROXY_CATALOG_DIR", t.TempDir())
			dir := t.TempDir()
			end := beijingEndOfTodaySoon(t)
			diskFixtureAccount(t, dir, "plain", map[string]any{
				"realm": "intl", "models": []string{"deepseek-v4.1-flash"},
			})
			diskFixtureAccount(t, dir, "today", map[string]any{
				"realm": "intl", "models": []string{"deepseek-v4.1-flash"},
				"credits": map[string]any{
					"remain": 10, "used": 0, "size": 10,
					"updated_at": float64(time.Now().Unix()),
					"packages": []any{map[string]any{
						"package_code": "p", "remain": 10,
						"expire_time": end.Format(time.RFC3339), "status": 0,
					}},
				},
			})
			saveAuthority(t, dir+"/settings.json", map[string]any{
				"api_keys": []any{map[string]any{
					"id": "rot", "key": "fixture", "enabled": true, "realm": "intl",
					"account_mode": "rotation", "rotation_accounts": []string{"plain", "today"},
				}},
				"default_realm":        "intl",
				"expiring_today_first": tc.enabled,
				"limits": map[string]any{"reserve_credits": map[string]any{
					"global": 0, "intl": 100,
				}},
			})
			p, err := readDiskPolicy(dir)
			if err != nil {
				t.Fatalf("readDiskPolicy: %v", err)
			}
			var todaySeen bool
			for i := range p.Accounts {
				if p.Accounts[i].UID == "today" {
					todaySeen = p.Accounts[i].Schedule.TodayFirst
				}
			}
			if todaySeen != tc.wantToday {
				t.Fatalf("today schedule TodayFirst=%v, want %v", todaySeen, tc.wantToday)
			}
			l, status, err := dispatch.New().Acquire(context.Background(), p.Config, dispatch.Input{
				Secret: p.Keys[0].Secret, Realm: "intl", Model: "deepseek-v4.1-flash",
			}, nil)
			if status != 200 || err != nil || l == nil {
				t.Fatalf("Acquire status=%d err=%v lease=%v", status, err, l)
			}
			got := l.Account.UID
			l.Release(200)
			if got != tc.wantChoice {
				t.Fatalf("Acquire picked %q, want %q", got, tc.wantChoice)
			}
		})
	}
}
