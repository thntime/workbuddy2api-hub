package main

import "testing"

func TestUpgradeVersionReportPattern(t *testing.T) {
	for _, tc := range []struct {
		version string
		want    bool
	}{
		{"2.7.4", true},
		{"2.7.4.3", true},
		{"2.7.4.3-rc.1", true},
		{"2.7.4-rc.1", true},
		{"v2.7.4.3", false},
		{"2.7.4.3.1", false},
		{"2.7.4.", false},
	} {
		if got := upgradeVersionRE.MatchString(tc.version); got != tc.want {
			t.Errorf("upgradeVersionRE.MatchString(%q)=%v, want %v", tc.version, got, tc.want)
		}
	}
}
