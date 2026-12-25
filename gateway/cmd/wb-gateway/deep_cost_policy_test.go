package main

import (
	"testing"
	"time"

	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

func TestDeepRowChatCostPolicyByRealm(t *testing.T) {
	for _, tc := range []struct {
		realm string
		want  string
	}{
		{"codearts", "codearts:unpriced"},
		{"raccoon", "raccoon:unpriced"},
		{"quwork", "quwork:unpriced"},
		{"intl", ""},
		{"cn", ""},
		{"", ""},
	} {
		lease := &dispatch.Lease{
			Key:     dispatch.Key{ID: "key"},
			Account: dispatch.Account{UID: "account", Realm: tc.realm},
		}
		row := deepRow("req", lease, "model", "model", "chat", "completed", 200,
			map[string]any{"prompt_tokens": float64(1)}, time.Now(), 0, false, false, "")
		got, ok := row["cost_policy"]
		if tc.want == "" {
			if ok {
				t.Fatalf("realm=%q chat row must not carry cost_policy, got %v", tc.realm, got)
			}
			continue
		}
		if !ok || got != tc.want {
			t.Fatalf("realm=%q cost_policy=%v present=%v, want %q", tc.realm, got, ok, tc.want)
		}
	}
}

func TestDeepRowNonChatDoesNotGainCostPolicy(t *testing.T) {
	for _, kind := range []string{"embedding", "image", "video", "audio", "web"} {
		for _, realm := range []string{"codearts", "raccoon", "quwork"} {
			lease := &dispatch.Lease{
				Key:     dispatch.Key{ID: "key"},
				Account: dispatch.Account{UID: "account", Realm: realm},
			}
			row := deepRow("req", lease, "model", "model", kind, "completed", 200,
				nil, time.Now(), 0, false, false, "")
			if got, ok := row["cost_policy"]; ok {
				t.Fatalf("kind=%q realm=%q must not carry cost_policy, got %v", kind, realm, got)
			}
		}
	}
}
