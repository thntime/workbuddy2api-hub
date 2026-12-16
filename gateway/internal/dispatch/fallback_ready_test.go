package dispatch

import (
	"testing"
	"time"
)

func TestAnyNotCoolingForModel(t *testing.T) {
	p := New()
	now := time.Unix(1_000_000, 0)
	p.now = func() time.Time { return now }
	accounts := []Account{
		{UID: "a", Expires: now.Add(time.Hour).Unix()},
		{UID: "b"},
	}
	if !p.AnyNotCoolingForModel(accounts, "demo") {
		t.Fatal("fresh accounts should be available")
	}
	p.RetryAfter("a", "demo", time.Minute)
	if !p.AnyNotCoolingForModel(accounts, "demo") {
		t.Fatal("b is still available after only a is cooling")
	}
	p.RetryAfter("b", "demo", time.Minute)
	if p.AnyNotCoolingForModel(accounts, "demo") {
		t.Fatal("all accounts cooling for demo should not be available")
	}
	if !p.AnyNotCoolingForModel(accounts, "other") {
		t.Fatal("model cooldown must not leak to another model")
	}
	now = now.Add(time.Minute + time.Second)
	if !p.AnyNotCoolingForModel(accounts, "demo") {
		t.Fatal("expired model cooldown should become available again")
	}
	p.CooldownAccount("a", time.Minute)
	p.CooldownAccount("b", time.Minute)
	if p.AnyNotCoolingForModel(accounts, "demo") {
		t.Fatal("account-wide cooldown should block every model")
	}
	expired := []Account{{UID: "old", Expires: now.Unix()}}
	if p.AnyNotCoolingForModel(expired, "demo") {
		t.Fatal("expired account should not be available")
	}
}
