package dispatch

import (
	"strings"
	"time"
)

// RouteKey uses the same authentication rules as admission. A missing or
// ambiguous credential cannot contribute an exit preference.
func RouteKey(cfg Config, secret string) (Key, bool) { return authenticate(cfg.Keys, secret) }

// Serves reports whether the key and account can serve model. clientNames are
// additional client-facing spellings (operator alias / unified name) accepted
// by the key restriction; the account must still serve model itself.
func (k Key) Serves(a Account, model string, clientNames ...string) bool {
	model = strings.ToLower(model)
	if !a.Enabled || (a.Expires > 0 && a.Expires <= time.Now().Unix()) ||
		!k.AllowsAccount(a.UID) ||
		len(a.Models) == 0 || !allows(a.Models, model) {
		return false
	}
	if allows(k.Models, model) {
		return true
	}
	for _, name := range clientNames {
		if allows(k.Models, strings.ToLower(strings.TrimSpace(name))) {
			return true
		}
	}
	return false
}

// AllowsModel 判断 Key 的模型限制是否允许 model；空列表表示不限制。
func (k Key) AllowsModel(model string) bool {
	return allows(k.Models, strings.ToLower(model))
}

// AllowsModel 对齐 dispatch 对账号的空列表即不限制规则。Key.Serves 刻意要求
// 账号模型列表非空，因此配额降级的可用性检查使用这个更宽松的账号侧判断。
func (a Account) AllowsModel(model string) bool {
	return len(a.Models) == 0 || allows(a.Models, strings.ToLower(model))
}
