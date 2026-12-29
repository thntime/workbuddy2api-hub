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

func TestDeepRowNonChatCostPolicy(t *testing.T) {
	// v2.9.4 起上游 deepRow 的 cost_policy 口径：CodeArts / Raccoon 整出口
	// 一律按 realm 标记 unpriced（realm 优先于 kind）；其它出口按 kind 标
	// embedding / audio / media。本地 QuWork 仍只有 chat 走 quwork:unpriced，
	// 非 chat 落到 kind 口径（与 Python wb_usage_events 一致）。
	for _, tc := range []struct {
		kind, realm, want string
	}{
		{"embedding", "codearts", "codearts:unpriced"},
		{"image", "codearts", "codearts:unpriced"},
		{"embedding", "raccoon", "raccoon:unpriced"},
		{"image", "raccoon", "raccoon:unpriced"},
		{"embedding", "quwork", "embedding"},
		{"image", "quwork", "media"},
		{"video", "quwork", "media"},
		{"tts", "quwork", "audio"},
		{"asr", "quwork", "audio"},
		{"web", "quwork", ""},
		{"audio", "quwork", ""},
		{"embedding", "intl", "embedding"},
		{"image", "intl", "media"},
		{"tts", "cn", "audio"},
		{"web", "cn", ""},
	} {
		lease := &dispatch.Lease{
			Key:     dispatch.Key{ID: "key"},
			Account: dispatch.Account{UID: "account", Realm: tc.realm},
		}
		row := deepRow("req", lease, "model", "model", tc.kind, "completed", 200,
			nil, time.Now(), 0, false, false, "")
		got, ok := row["cost_policy"]
		if tc.want == "" {
			if ok {
				t.Fatalf("kind=%q realm=%q must not carry cost_policy, got %v", tc.kind, tc.realm, got)
			}
			continue
		}
		if !ok || got != tc.want {
			t.Fatalf("kind=%q realm=%q cost_policy=%v present=%v, want %q", tc.kind, tc.realm, got, ok, tc.want)
		}
	}
}
