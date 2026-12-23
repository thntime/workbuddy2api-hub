# -*- coding: utf-8 -*-
"""wb_outbound.py — 出口共用的代理 opener 缓存。

结构评审 Step 3：把 Raccoon / CodeArts / QuWork 各自重复的
`_OPENER_CACHE + _OPENER_LOCK + _DIRECT_OPENER + _opener(proxy)` 收敛成一份
共享实现。这里只做 opener 的构造与缓存，不接管请求发送、重试或回退策略。

语义边界（不要简单统一）：
  * `opener(proxy)` 在 proxy 为空时返回 forced-direct opener
    （`urllib.request.ProxyHandler({})`），刻意忽略进程环境代理 —— 这是
    wb_raccoon._opener / wb_codearts._opener 的旧行为；绑定了槽的账号按
    槽 URL 取缓存 opener（HTTP(S) 走 ProxyHandler，SOCKS5(S) 走 wb_socks5）。
  * wb_quwork 的空 proxy 路径仍走 `urllib.request.urlopen`（保留环境代理
    语义），只有非空 proxy 才用这里的缓存 opener；该分支留在
    wb_quwork.transport._open_url 里，不经过本模块的 forced-direct 默认值。
  * wb_accounts.opener_for_proxy 还有 wb_upstream_pool / shared_ssl_context /
    keepalive 特殊路径，语义不等价，刻意不迁移到本模块。
"""

import threading
import urllib.request


OPENER_CACHE = {}
OPENER_LOCK = threading.Lock()
DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def opener(proxy="", fallback_urllib=False):
    """Return the cached opener pinned to one proxy slot.

    Empty/blank proxy returns the shared forced-direct opener. A non-empty
    proxy is built once per URL and cached (one exit per account). With
    ``fallback_urllib=True`` (wb_quwork's old behaviour) a malformed SOCKS5
    URL falls back to urllib's ProxyHandler instead of raising; Raccoon /
    CodeArts keep the strict wb_socks5 behaviour (default False).
    """
    proxy = str(proxy or "").strip()
    if not proxy:
        return DIRECT_OPENER
    with OPENER_LOCK:
        found = OPENER_CACHE.get(proxy)
        if found is not None:
            return found
        if fallback_urllib:
            try:
                import wb_socks5
                found = wb_socks5.build_opener(proxy)
            except Exception:
                found = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            import wb_socks5
            found = wb_socks5.build_opener(proxy)
        OPENER_CACHE[proxy] = found
        return found
