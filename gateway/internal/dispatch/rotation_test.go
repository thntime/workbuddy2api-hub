package dispatch

import (
	"testing"
	"time"
)

func TestKeyAllowsAccountRotation(t *testing.T) {
	allow := Key{Accounts: []string{"a"}}
	if !allow.AllowsAccount("a") || allow.AllowsAccount("b") {
		t.Fatal("allow-list scope")
	}
	if !(Key{}).AllowsAccount("any") {
		t.Fatal("empty allow-list must remain unrestricted")
	}
	rotation := Key{
		AccountMode:      "rotation",
		Accounts:         []string{"legacy"},
		RotationAccounts: []string{"b", "a"},
	}
	if !rotation.AllowsAccount("b") || rotation.AllowsAccount("legacy") {
		t.Fatal("rotation must ignore the legacy allow-list")
	}
	if (Key{AccountMode: "rotation", Accounts: []string{"a"}}).AllowsAccount("a") {
		t.Fatal("empty rotation must fail closed")
	}
}

func TestAcquireRotationOrderOverridesPriorityAndWeights(t *testing.T) {
	c, in := fixture()
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].Accounts = []string{"a"}
	c.Keys[0].RotationAccounts = []string{"b", "a"}
	c.Accounts[0].Priority = 100
	c.Accounts[0].Weight = 9
	c.Accounts[1].Priority = 0
	c.Accounts[1].Weight = 1
	p := New()
	for i := 0; i < 2; i++ {
		l := acquire(t, p, c, in, nil, 200)
		if l.Account.UID != "b" {
			t.Fatalf("rotation picked %q, want b", l.Account.UID)
		}
		l.Release(200)
	}
	in.Exclude = []string{"b"}
	l := acquire(t, p, c, in, nil, 200)
	if l.Account.UID != "a" {
		t.Fatalf("rotation fallback picked %q, want a", l.Account.UID)
	}
	l.Release(200)
}

func TestEmptyRotationFailsClosed(t *testing.T) {
	c, in := fixture()
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].Accounts = []string{"a"}
	c.Keys[0].RotationAccounts = []string{}
	acquire(t, New(), c, in, nil, 503)
}

func TestCatalogAndServesUseRotationScope(t *testing.T) {
	c, in := fixture()
	c.Accounts[0].Models = []string{"a-only"}
	c.Accounts[1].Models = []string{"b-only"}
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].Accounts = []string{"a"}
	c.Keys[0].RotationAccounts = []string{"b"}
	ids, ok := Catalog(c, in.Secret, "cn", nil)
	if !ok || len(ids) != 1 || ids[0] != "b-only" {
		t.Fatalf("catalog=%v ok=%v, want b-only", ids, ok)
	}
	if c.Keys[0].Serves(c.Accounts[0], "a-only") || !c.Keys[0].Serves(c.Accounts[1], "b-only") {
		t.Fatal("serves ignored rotation scope")
	}
}

func TestLeaseClonesRotationAccounts(t *testing.T) {
	c, in := fixture()
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].RotationAccounts = []string{"a", "b"}
	l := acquire(t, New(), c, in, nil, 200)
	l.Key.RotationAccounts[0] = "mutated"
	if c.Keys[0].RotationAccounts[0] != "a" {
		t.Fatal("lease exposed rotation scope")
	}
	l.Release(200)
}

func TestAcquireRotationTodayFirstAndFallback(t *testing.T) {
	c, in := fixture()
	now := time.Unix(1_920_000_000, 0)
	p := New()
	p.now = func() time.Time { return now }
	mk := func(uid string, schedule CreditSchedule) Account {
		a := c.Accounts[0]
		a.UID = uid
		a.Schedule = schedule
		a.Priority = 0
		a.Weight = 1
		a.Models = nil
		return a
	}
	c.Accounts = []Account{
		mk("a-first", CreditSchedule{}),
		mk("b-late", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(8 * time.Hour).Unix()}),
		mk("z-tied", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(time.Hour).Unix()}),
		mk("m-tied", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(time.Hour).Unix()}),
		mk("e-tomorrow", CreditSchedule{Until: now.Add(14 * time.Hour).Unix(), Urgency: 10, Weight: 4}),
		mk("outside", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(time.Minute).Unix()}),
	}
	for i := range c.Accounts {
		if c.Accounts[i].UID == "e-tomorrow" {
			c.Accounts[i].Priority = 100
			c.Accounts[i].Weight = 9
		}
	}
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].RotationAccounts = []string{"a-first", "b-late", "z-tied", "m-tied", "e-tomorrow"}
	index := func(uid string) int {
		t.Helper()
		for i := range c.Accounts {
			if c.Accounts[i].UID == uid {
				return i
			}
		}
		t.Fatalf("missing account %s", uid)
		return -1
	}
	picked := func() string {
		t.Helper()
		l := acquire(t, p, c, in, nil, 200)
		got := l.Account.UID
		l.Release(200)
		return got
	}

	// 今日候选按到期时刻升序；同一秒按轮播列表（z-tied 在 m-tied 前）而非 uid。
	if got := picked(); got != "z-tied" {
		t.Fatalf("rotation today-first picked %q, want z-tied", got)
	}
	c.Accounts[index("z-tied")].Schedule = CreditSchedule{}
	if got := picked(); got != "m-tied" {
		t.Fatalf("rotation today-first picked %q after z-tied drained, want m-tied", got)
	}
	c.Accounts[index("m-tied")].Schedule = CreditSchedule{}
	if got := picked(); got != "b-late" {
		t.Fatalf("rotation today-first picked %q after ties drained, want b-late", got)
	}
	c.Accounts[index("b-late")].Schedule = CreditSchedule{TodayFirst: true, TodayUntil: now.Unix()}
	// 今日候选耗尽后严格回列表顺序，不借用优先级、手动权重或临期加权。
	if got := picked(); got != "a-first" {
		t.Fatalf("rotation fallback picked %q, want list-first a-first", got)
	}
}

func TestAcquireRotationTodayFirstSkipsCoolingAndExcluded(t *testing.T) {
	c, in := fixture()
	now := time.Unix(1_920_000_000, 0)
	p := New()
	p.now = func() time.Time { return now }
	mk := func(uid string, schedule CreditSchedule) Account {
		a := c.Accounts[0]
		a.UID = uid
		a.Schedule = schedule
		a.Priority = 0
		a.Weight = 1
		a.Models = nil
		return a
	}
	c.Accounts = []Account{
		mk("plain", CreditSchedule{}),
		mk("cooled", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(time.Hour).Unix()}),
		mk("excluded", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(2 * time.Hour).Unix()}),
		mk("healthy", CreditSchedule{TodayFirst: true, TodayUntil: now.Add(5 * time.Hour).Unix()}),
	}
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].RotationAccounts = []string{"plain", "cooled", "excluded", "healthy"}
	p.cooldown[scope{uid: "cooled"}] = now.Add(time.Hour)
	in.Exclude = []string{"excluded"}
	l := acquire(t, p, c, in, nil, 200)
	if l.Account.UID != "healthy" {
		t.Fatalf("rotation today-first picked %q, want healthy", l.Account.UID)
	}
	l.Release(200)
	in.Exclude = nil
	l = acquire(t, p, c, in, nil, 200)
	if l.Account.UID != "excluded" {
		t.Fatalf("rotation today-first picked %q, want excluded", l.Account.UID)
	}
	l.Release(200)
}

func TestAcquireRotationNeedsTodayFirstFlag(t *testing.T) {
	c, in := fixture()
	now := time.Unix(1_920_000_000, 0)
	p := New()
	p.now = func() time.Time { return now }
	c.Accounts[1].Schedule = CreditSchedule{TodayFirst: false, TodayUntil: now.Add(time.Hour).Unix()}
	c.Keys[0].AccountMode = "rotation"
	c.Keys[0].RotationAccounts = []string{"a", "b"}
	l := acquire(t, p, c, in, nil, 200)
	if l.Account.UID != "a" {
		t.Fatalf("rotation picked %q without TodayFirst flag, want list-first a", l.Account.UID)
	}
	l.Release(200)
}
