package dispatch

import "testing"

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
