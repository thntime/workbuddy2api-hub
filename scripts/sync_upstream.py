#!/usr/bin/env python3
"""把上游新稳定版本合并进本仓库的辅助脚本（供 sync-upstream.yml 调用）。

只做四件事，测试与推送交给 workflow：
1. 找出上游最新的稳定 tag（vX.Y.Z，草稿与预发布一律跳过）；
2. 与本仓库 backend/wb_proxy.py 里的 server_version 比较，判断是否真有新版；
3. 按固定规则解决合并冲突：冲突块取上游内容，再把「版本号四段式」与
   「仓库/镜像地址保持 thntime」两条本仓库规则重新应用上去；
4. 把版本号统一成上游的 X.Y.Z 加第四段 0。

遇到规则表以外的冲突文件一律报错退出，绝不猜着自动解决——自动合并把没审过的
代码推进 main，比不合并更糟。

用法：
    python scripts/sync_upstream.py check      # 只判断有没有新版，输出到 GITHUB_OUTPUT
    python scripts/sync_upstream.py merge      # 执行合并 + 解决冲突 + 改版本号
"""

import io
import os
import re
import subprocess
import sys

UPSTREAM_URL = "https://github.com/niyouqianma/workbuddy2api-hub.git"
STABLE_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
VERSION_FILE = "backend/wb_proxy.py"

# 冲突文件 -> 在该文件的冲突块里，需要把上游的 X.Y.Z 改写成的样子。
# 键是文件路径，值是按 {ver}（三段版本号）格式化的 (old, new) 规则。
CONFLICT_RULES = {
    "README.md": [
        ("https://github.com/niyouqianma/workbuddy2api-hub",
         "https://github.com/thntime/workbuddy2api-hub"),
        ("Release-v{ver}-2496ED", "Release-v{ver}.0-2496ED"),
        ('alt="Version {ver}"', 'alt="Version {ver}.0"'),
        (":v{ver}`", ":v{ver}.0`"),
    ],
    "README_EN.md": [
        ("https://github.com/niyouqianma/workbuddy2api-hub",
         "https://github.com/thntime/workbuddy2api-hub"),
        ("Release-v{ver}-2496ED", "Release-v{ver}.0-2496ED"),
        ('alt="Version {ver}"', 'alt="Version {ver}.0"'),
        (":v{ver}`", ":v{ver}.0`"),
    ],
    "docs/NAS-DOCKER.md": [
        ("ghcr.io/niyouqianma/workbuddy2api-hub",
         "ghcr.io/thntime/workbuddy2api-hub"),
        (":v{ver}`", ":v{ver}.0`"),
    ],
    "wrt/openwrt/workbuddy2api/Makefile": [
        ("PKG_VERSION:={ver}", "PKG_VERSION:={ver}.0"),
        ("PKG_MAINTAINER:=niyouqianma", "PKG_MAINTAINER:=thntime"),
    ],
    "docker-compose.yml": [],
    "docs/CHANGELOG.md": [],
    "backend/wb_proxy.py": [
        ('"version": "{ver}",',
         '"version": "{ver}.0",\n'
         '        # 运行信息里的两行：项目名与更新源。两者原先只存在于前端读取端，\n'
         '        # 后端从不返回，页面只能画成 "-"。\n'
         '        "project": "WorkBuddy2API-Hub",\n'
         '        "update_repository": wb_updates.configured_repository(),'),
        ('server_version = "wb-proxy/{ver}"', 'server_version = "wb-proxy/{ver}.0"'),
    ],
    "backend/wb_updates.py": [
        ("niyouqianma/workbuddy2api-hub", "thntime/workbuddy2api-hub"),
        # v2.9.2 上游把 VERSION_RE 收紧为三段以配合 SemVer 构建元数据；本仓库
        # 的四段版本号（a.b.c.d）仍要能被解析，否则自建发行版检查更新失效。
        ('VERSION_RE = re.compile(r"^v?(\\d+)\\.(\\d+)\\.(\\d+)$")',
         'VERSION_RE = re.compile(r"^v?(\\d+)\\.(\\d+)\\.(\\d+)(?:\\.(\\d+))?$")'),
    ],
    "backend/wb_update_portable.py": [
        ("niyouqianma/workbuddy2api-hub", "thntime/workbuddy2api-hub"),
    ],
    # 这两个文件的冲突是「本地功能 + 上游新功能」并存，不能取单侧：
    # 具体由 CONFLICT_MERGERS 里的专用函数逐块合并。
    "gateway/cmd/wb-gateway/deep_engine.go": [],
    "tests/_test_expiring_priority.py": [],
    # v2.8.7 起的新冲突：上游的并发安全修复 + 本地轮播名单 / 刷新锁 / QuWork 定制。
    # 这四类冲突逐块由 CONFLICT_MERGERS 里的专用函数合并，不能取单侧。
    "backend/wb_accounts.py": [],
    "backend/wb_codearts.py": [],
    "frontend/dashboard.html": [],
    "gateway/cmd/wb-gateway/catalog_metadata.go": [],
    # v2.8.8 起：上游重写会话亲和注释，本地保留轮播账号名单的拷贝。
    "gateway/internal/dispatch/dispatch.go": [],
    # v2.9.0 起：上游在 accounts 里新增 wb_raccoon 导入，与本地 wb_realm_registry
    # 导入相邻；management_pool 里两边各补一个出口的槽位计数。都逐块合并。
    "backend/wb_management_accounts.py": [],
    "backend/wb_management_pool.py": [],
    # v2.9.2 起：两边都把 checkin 测试里写死的日期改成动态 today，语义相同、
    # 写法不同（本地用字符串拼接 / 上游用 f-string），冲突块保留本地写法。
    "tests/_test_checkin_state.py": [],
    # v2.9.4 起：上游的 CodeArts 默认并发 1、CST 变量改名、未列明模型 default
    # 优先、ServesUnlisted、Windows feeder 模块，都与本地多出口 / 北京时间注释 /
    # quwork 顺序 / Key.AllowsModel / 本地模块清单冲突，逐块合并而非取单侧。
    "backend/wb_scheduler.py": [],
    "gateway/cmd/wb-gateway/disk_providers_chat.go": [],
    "gateway/cmd/wb-gateway/disk_settings_schedule.go": [],
    "gateway/cmd/wb-gateway/routing.go": [],
    "gateway/internal/dispatch/routing.go": [],
    "release/portable.txt": [],
    # v2.9.6 起：上游新增路由顺序、慢速模式与代理健康检查，和本地 QuWork、
    # 早切余量、小浣熊轮播、模型守卫、出口登记表并存，逐块合并而非取单侧。
    "backend/wb_classic_upstream.py": [],
    "backend/wb_management_settings.py": [],
    "backend/wb_raccoon.py": [],
    "backend/wb_realm_fallback.py": [],
    "backend/wb_settings.py": [],
    # v2.9.7 起：上游 API Key 新增 pool_scope 字段，本地保留轮播账号模式字段。
    "backend/wb_management_http.py": [],
    "gateway/cmd/wb-gateway/disk_settings_keys.go": [],
}

# 这些文件的冲突块要保留两边：上游新条目在上，本地条目在下。
KEEP_BOTH_FILES = {"docs/CHANGELOG.md"}

BLOCK_RE = re.compile(
    r"<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n",
    re.S,
)


def _split_call_args(text):
    """按顶层逗号拆函数实参（忽略嵌套括号与字符串里的逗号）。"""
    args = []
    depth = 0
    quote = ""
    start = 0
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in ('"', "'", "`"):
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            args.append(text[start:index].strip())
            start = index + 1
        index += 1
    args.append(text[start:].strip())
    return args


def _merge_deep_engine_conflict(ours, theirs):
    """deep_engine.go：本地定制与上游 CodeArts timing/国际版试用激活并存。

    本轮出现三种形状，按内容识别；认不出就报错，绝不静默取单侧。
    """
    if ("initialUnavailable" in ours and "revocationBreakerErr = revErr" in theirs
            and "\t\t\tif started {\n" in theirs):
        # v2.9.6：上游新增 401 撤销熔断错误分支；本地保留初始无候选时的
        # 模型降级链与更精确的 started && last != nil 判断。两者都留。
        marker = "\t\t\tif started {\n"
        cut = theirs.rfind(marker)
        if cut < 0:
            raise SystemExit("deep_engine.go 撤销熔断冲突形状已变化，需人工处理")
        return theirs[:cut] + ours
    if ("earlySwitchTarget" in ours and "prevSlow" in theirs
            and "dropAccountIdle(prev)" in theirs):
        # v2.9.6：上游在拿到租约后释放慢速模式旧账号的空闲连接；本地随后做
        # 提前切换模型与费用投影。两个 if 块各自闭合，公共右花括号留给本地块。
        return theirs.rstrip("\n") + "\n\t\t}\n" + ours
    if "saw6004 && !blocked" in ours and "trippedBreakerNow" in theirs:
        # v2.9.6：上游新增 401 撤销熔断状态；本地 6004 模型降级块保留，
        # 熔断触发时不再继续模型降级。先闭合上游两层 if，再接本地块。
        if "if saw6004 && !blocked &&" not in ours:
            raise SystemExit("deep_engine.go 6004 降级冲突形状已变化，需人工处理")
        local = ours.replace(
            "if saw6004 && !blocked &&",
            "if saw6004 && !blocked && !trippedBreakerNow &&",
            1,
        )
        return theirs.rstrip("\n") + "\n\t\t\t}\n\t\t}\n" + local
    if ("ModelsOnlyAvailable" in theirs and "FilterModelsByKey" in theirs
            and "ExposedModels" in theirs and "ModelsOnlyAvailable" not in ours):
        # v2.9.4：上游 deepPolicy 新增三个模型过滤/暴露字段；本地把整块字段
        # gofmt 对齐过，冲突只是对齐差异。保留本地对齐，把上游新字段插进同一组。
        new_fields = {}
        for line in theirs.splitlines():
            match = re.match(r"^\t([A-Za-z0-9_]+)\s+(.+?)\s+(`[^`]+`)\s*$", line)
            if match and match.group(1) in (
                    "ModelsOnlyAvailable", "FilterModelsByKey", "ExposedModels"):
                new_fields[match.group(1)] = (match.group(2), match.group(3))
        if len(new_fields) != 3:
            raise SystemExit("deep_engine.go 的 deepPolicy 新字段形状已变化，需人工处理")
        rows = []
        for line in ours.splitlines():
            match = re.match(r"^\t([A-Za-z0-9_]+)\s+(.+?)\s+(`[^`]+`)\s*$", line)
            if match:
                rows.append((match.group(1), (match.group(2), match.group(3))))
                if match.group(1) == "AgentModels":
                    for name in ("ModelsOnlyAvailable", "FilterModelsByKey", "ExposedModels"):
                        rows.append((name, new_fields[name]))
            else:
                rows.append((None, line))
        if not any(name == "ModelsOnlyAvailable" for name, _ in rows):
            raise SystemExit("deep_engine.go 的 deepPolicy AgentModels 锚点已丢失，需人工处理")
        max_name = max(len(name) for name, _ in rows if name)
        max_type = max(len(value[0]) for name, value in rows if name)
        out_lines = []
        for name, value in rows:
            if name is None:
                out_lines.append(value)
            else:
                out_lines.append(
                    "\t" + name.ljust(max_name + 1) + value[0].ljust(max_type + 1) + value[1]
                )
        return "\n".join(out_lines) + "\n"
    if "lookupModel" in theirs and "routeRequested" in ours:
        # v2.9.4：上游用 lookupModel 记住降级后的模型；本地 routeRequested
        # 做同一件事（所有降级路径都会更新它）。统一用 routeRequested，
        # 合并后由 ensure_deep_engine_fallback_unification 删掉 lookupModel 声明。
        return ours
    if ("saw6004 && !blocked" in ours
            and "resolveModelFallbackCandidates(p, a.Realm, initialModel, cfg.Accounts)" in theirs):
        # v2.9.4：上游新增 429 模型降级，本地已有 6004 降级链。两套都是真功能：
        # 本地块先跑（它会确认候选账号可用）；本地没选出候选时再走上游 429 块。
        if not ours.rstrip().endswith("saw6004 = false"):
            raise SystemExit("deep_engine.go 的 6004 降级块形状已变化，需人工处理")
        old = (
            "\t\t\t\tfallbackActive = true\n"
            "\t\t\t\tinitialModel = nextModel\n"
        )
        new = (
            '\t\t\t\tif fallbackFrom == "" {\n'
            "\t\t\t\t\tfallbackFrom = initialModel\n"
            "\t\t\t\t}\n"
            "\t\t\t\trouteRequested = nextModel\n"
            "\t\t\t\tvisitedModels[strings.ToLower(nextModel)] = true\n"
            "\t\t\t\tinitialModel = nextModel\n"
        )
        if old not in theirs:
            raise SystemExit("deep_engine.go 的 429 降级块形状已变化，需人工处理")
        theirs = theirs.replace(old, new, 1)
        # 原来冲突块后的公共 `continue` 属于本地块的内层 if；拼接后它会被
        # 上游块接走，所以这里必须给本地块补回 continue 再闭合两层 if。
        return ours.rstrip("\n") + "\n\t\t\t\tcontinue\n\t\t\t}\n\t\t}\n" + theirs
    if ('row["iso"]' in theirs and 'row["fallback_from"]' in ours
            and "deepRow(" in ours and "providerDone" in ours):
        # v2.9.4：上游在 deepRow 之后补 iso 字段；本地保留 fallback_from 与
        # 自动重试标记，两段赋值都留。
        if not ours.rstrip("\n").endswith('row["fallback_from"] = fallbackFrom'):
            raise SystemExit("deep_engine.go 的 deepRow 冲突形状已变化，需人工处理")
        lines = theirs.splitlines(keepends=True)
        if not lines or "row := deepRow(" not in lines[0]:
            raise SystemExit("deep_engine.go 的 deepRow iso 冲突形状已变化，需人工处理")
        return ours + "\t}\n" + "".join(lines[1:])
    if "written.onContent = func()" in ours and "var providerDone time.Time" in theirs:
        # 本地 deepWriter.onContent 首字回填回调 + 上游 providerDone 变量声明。
        return ours + theirs
    if "out.upstreamCode == 6004" in ours and "workBuddyTrialNotActivated" in theirs:
        # 上游试用激活块在前、本地 6004 模型额度记录块在后。上游块的两个
        # 右花括号原本是冲突块后的公共行，换序后要在这里补回；本地块仍由
        # 公共行闭合。
        return theirs + "\t\t\t}\n\t\t}\n" + ours
    if "AgentModels" in theirs and "AgentModels" not in ours and "FreeModelsByRealm" in ours:
        # v2.8.7 给 deepPolicy 新增 AgentModels 字段；本地刚把整块字段 gofmt
        # 对齐过，两边只在空白上冲突。保留本地对齐并补上上游新字段。
        if not re.search(
            r'^\tAgentModels\s+\[\]string\s+`json:"agent_models,omitempty"`\n', theirs, re.M
        ):
            raise SystemExit("deep_engine.go 的 AgentModels 字段形状已变化，需人工处理")
        ours_fields = {line.strip().split()[0] for line in ours.splitlines() if line.strip()}
        theirs_fields = {line.strip().split()[0] for line in theirs.splitlines() if line.strip()}
        if theirs_fields - ours_fields != {"AgentModels"}:
            raise SystemExit("deep_engine.go 的 deepPolicy 冲突不再只是新增 AgentModels，需人工处理")
        lines = ours.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.lstrip().startswith("Aliases "):
                lines.insert(
                    index + 1,
                    '\tAgentModels       []string                     `json:"agent_models,omitempty"`\n',
                )
                return "".join(lines)
        raise SystemExit("deep_engine.go 的 deepPolicy Aliases 锚点已丢失，需人工处理")
    if "deepRow(" in ours and "deepRow(" in theirs and "providerDone" in theirs:
        ours_call = re.search(r"^(\s*)row := deepRow\((.*)\)\n(.*)$", ours, re.S)
        theirs_call = re.search(r"^\s*row := deepRow\((.*)\)\n", theirs)
        if not (ours_call and theirs_call):
            raise SystemExit("deep_engine.go 的 deepRow 冲突形状已变化，需人工处理")
        ours_args = _split_call_args(ours_call.group(2))
        theirs_args = _split_call_args(theirs_call.group(1))
        if len(theirs_args) <= len(ours_args):
            raise SystemExit("deep_engine.go 的 deepRow 参数冲突形状已变化，需人工处理")
        # 本地改的是重试条件实参（len(input.Exclude) > 0 || fallbackFrom != ""）；
        # 上游在末尾追加了 providerDone。保留本地实参并追加尾部新实参。
        extra_args = theirs_args[len(ours_args):]
        if "providerDone" not in extra_args:
            raise SystemExit("deep_engine.go 的 deepRow 未找到 providerDone，需人工处理")
        combined = ", ".join(ours_args + extra_args)
        return ours_call.group(1) + "row := deepRow(" + combined + ")\n" + ours_call.group(3)
    if "providerRequestEffort" in ours and "var providerTruncated string" in theirs:
        # v2.9.0：上游新增 provider 工具调用截断变量；本地对 provider 的 effort
        # 覆盖必须保留。
        return ours + theirs
    if ("timing.truncatedToolCall" in theirs
            and 'a.Realm == "raccoon" || a.Realm == "quwork"' in ours):
        # v2.9.0：上游在 timing != nil 内记录 truncatedToolCall；本地的
        # raccoon/quwork 首字分支是接在这个 if 后面的 else if，故上游片段在前。
        return theirs + ours
    if ("deepRetryCap" in theirs
            and 'a.Realm == "quwork" && out.kind == "http_error" && status == 403' in ours):
        # v2.9.0：上游把固定 2 次重试换成 deepRetryCap(...)；本地 quwork 403
        # 也进入 retryPreEmit，沿用同一上限表达式。
        old = "len(input.Exclude) < 2"
        if old not in ours:
            raise SystemExit("deep_engine.go 重试上限冲突形状已变化，需人工处理")
        return ours.replace(
            old,
            "len(input.Exclude) < deepRetryCap(len(cfg.Accounts), status == 429 || retryPreEmit)",
            1,
        )
    raise SystemExit("deep_engine.go 冲突形状已变化，需人工处理")


def _merge_expiring_priority_conflict(ours, theirs):
    """_test_expiring_priority.py：同一偶发测试的两种修法，采用上游的北京时间日终基线。"""
    if "end_of_today" in theirs and "secs_left" in theirs:
        # 上游改法已覆盖本地 next_midnight 修法要解决的午夜边界；本地新增的
        # _today_credits(now=...) 参数与边界测试不在冲突块里，会自动保留。
        return theirs
    if "_today_credits" in ours and "_today_credits" in theirs:
        if "now=now_ts" in theirs:
            return theirs
        merged = re.sub(
            r"credits=self\._today_credits\((.+?)\)\)",
            r"credits=self._today_credits(\1, now=now_ts))",
            theirs,
        )
        if "now=now_ts" not in merged:
            raise SystemExit("_test_expiring_priority.py 的 now 注入失败，需人工处理")
        # 上一条用的是上游更宽的 10 秒余量（secs_left - 10），同时保留本地
        # 的确定性 now_ts 注入，避免测试读两次 time.time() 造成新的边界抖动。
        return merged
    raise SystemExit("_test_expiring_priority.py 冲突形状已变化，需人工处理")


def _merge_wb_accounts_conflict(ours, theirs):
    """wb_accounts.py：上游按账号文件锁/回滚 + 本地轮播名单同步。"""
    if ("remove_account_from_rotation_keys" in ours
            and "clear_pushed_device_token" in theirs):
        # v2.9.2：上游在 remove() 成功后清理该账号推送的 device token（仍在
        # 文件锁内）；本地在锁外同步轮播名单。先保留上游的 token 清理块，
        # 再接上本地原有的轮播清理与 return True。
        if "            return True\n" not in theirs:
            raise SystemExit("wb_accounts.py 删除账号冲突形状已变化，需人工处理")
        if "        return True\n" not in ours:
            raise SystemExit("wb_accounts.py 删除账号冲突形状已变化，需人工处理")
        return theirs.replace("            return True\n", "", 1) + ours
    if ("def _pick_from(self, snapshot, exclude, model, page=None):" in theirs
            and 'getattr(allowed, "rotation_order", None)' in ours):
        # v2.9.0：上游把 pick() 拆成 pick()+_pick_from() 并加登录预热分流。
        # 本地轮播顺序块与上游新 pick() 不在同一个冲突块里：这里先采用上游
        # 的 _pick_from 定义，ensure_wb_accounts_pick_rotation() 随后把本地
        # 轮播块重放进上游新 pick()。
        return theirs
    if "created = False" in ours and "Outermost per-uid _account_path_lock" in theirs:
        # v2.8.8 把 add() 的最外层锁提前到 per-uid 文件锁，列表更新改为保存成功后
        # 重新按 uid 查找。本地不再需要 created 变量：轮播名单同步改用
        # existing is None 判断（见下一分支），这里直接采用上游的锁结构。
        return theirs
    if ("wb_settings.add_account_to_rotation_keys" in ours
            and "if prev is not None and prev is not account:" in theirs):
        # v2.8.8：add() 改为先落盘、成功后才在 _lock 内替换/追加池列表（失败不污染
        # 内存）。以上游新结构为骨架，在新增账号的成功路径补回本地轮播名单同步；
        # remove() 同样在成功后同步轮播名单。
        marker = "        self.apply_expiring_window()\n        return account\n"
        if marker not in theirs:
            raise SystemExit("wb_accounts.py 新增账号冲突形状已变化，需人工处理")
        out = theirs.replace(
            marker,
            "        self.apply_expiring_window()\n"
            "        if existing is None:\n"
            "            try:\n"
            "                wb_settings.add_account_to_rotation_keys(\n"
            '                    self.dir, account.uid, getattr(account, "realm", ""))\n'
            "            except Exception as exc:\n"
            '                self.log("rotation list sync on add failed for %s: %s"\n'
            '                         % (str(getattr(account, "uid", ""))[:8], exc))\n'
            "        return account\n",
            1,
        )
        old_remove = (
            "            with self._lock:\n"
            "                self.accounts[:] = [a for a in self.accounts if a.uid != uid]\n"
            "            return True\n"
        )
        new_remove = (
            "            with self._lock:\n"
            "                self.accounts[:] = [a for a in self.accounts if a.uid != uid]\n"
            "        try:\n"
            "            wb_settings.remove_account_from_rotation_keys(self.dir, uid)\n"
            "        except Exception as exc:\n"
            '            self.log("rotation list sync on remove failed for %s: %s"\n'
            '                     % (str(uid or "")[:8], exc))\n'
            "        return True\n"
        )
        if old_remove not in out:
            raise SystemExit("wb_accounts.py 删除账号冲突形状已变化，需人工处理")
        return out.replace(old_remove, new_remove, 1)
    if "created = True" in ours and "_account_path_lock" in theirs:
        # 上游把 add() 改成持锁写入并在失败时回滚；本地在成功添加后同步
        # 「轮播列表」。把 created 标记放回 append 分支，后面的本地同步代码
        # 原本就在冲突块外，会继续执行。
        anchor = (
            "                else:\n"
            "                    self.accounts.append(account)\n"
            "                try:\n"
        )
        if anchor not in theirs:
            raise SystemExit("wb_accounts.py 新增账号冲突形状已变化，需人工处理")
        return theirs.replace(
            anchor,
            "                else:\n"
            "                    self.accounts.append(account)\n"
            "                    created = True\n"
            "                try:\n",
            1,
        )
    if "remove_account_from_rotation_keys" in ours and "account._retired = True" in theirs:
        # 上游的 remove() 在文件锁里 retired + delete 后直接 return True；
        # 本地要在锁外同步轮播名单再返回 removed。
        if "            return True\n" not in theirs:
            raise SystemExit("wb_accounts.py 删除账号冲突形状已变化，需人工处理")
        head = theirs.replace("            return True\n", "", 1)
        parts = ours.split("            removed = True\n", 1)
        if len(parts) != 2:
            raise SystemExit("wb_accounts.py 删除账号冲突形状已变化，需人工处理")
        return head + "            removed = True\n" + parts[1]
    raise SystemExit("wb_accounts.py 冲突形状已变化，需人工处理")


def _merge_wb_codearts_conflict(ours, theirs):
    """wb_codearts.py：本地跨进程刷新锁 + 上游 strict_refresh 返回值约定。"""
    if "def set_reserve_credits" in ours and "def slow_active_uid" in theirs:
        # v2.9.6：上游新增慢速模式三个方法；本地可编辑积分保留列的方法保留。
        return ours.rstrip("\n") + "\n\n" + theirs
    if ("rotation_order" in ours and "pinned_uid = self._slow_active_uid" in theirs
            and 'slow.get("active")' in theirs):
        # v2.9.6：上游慢速模式与本地轮播顺序并存。轮播仍按名单顺序，
        # 但并发上限改走慢速模式的有效上限，并同步慢速模式活动账号。
        pinned = "            pinned_uid = self._slow_active_uid\n"
        slow_marker = '        if slow.get("active"):\n'
        if not theirs.startswith(pinned) or slow_marker not in theirs:
            raise SystemExit("wb_codearts.py 慢速模式冲突形状已变化，需人工处理")
        if "a.active_concurrent < a.max_concurrent" not in ours:
            raise SystemExit("wb_codearts.py 轮播并发冲突形状已变化，需人工处理")
        rotation = ours.replace(
            "a.active_concurrent < a.max_concurrent",
            "a.active_concurrent < self._eff_max_concurrent(a, slow)",
            1,
        )
        old_tail = (
            "            pool.sort(key=lambda a: order.get(a.uid, len(order)))\n"
            "            return pool[0]\n"
        )
        new_tail = (
            "            pool.sort(key=lambda a: order.get(a.uid, len(order)))\n"
            "            chosen = pool[0]\n"
            '            if slow.get("active"):\n'
            "                with self._lock:\n"
            "                    self._slow_active_uid = chosen.uid\n"
            "            return chosen\n"
        )
        if old_tail not in rotation:
            raise SystemExit("wb_codearts.py 轮播排序冲突形状已变化，需人工处理")
        rotation = rotation.replace(old_tail, new_tail, 1)
        slow = theirs[theirs.index(slow_marker):]
        old_usable = (
            "                return (acct.uid not in exclude\n"
            "                        and (allowed_accounts is None or acct.uid in allowed_accounts)\n"
            "                        and acct.healthy(now)\n"
            "                        and acct.model_usable(model, now))\n"
        )
        new_usable = (
            "                return (acct.uid not in exclude\n"
            "                        and (allowed_accounts is None or acct.uid in allowed_accounts)\n"
            "                        and acct.healthy(now)\n"
            "                        and acct.model_usable(model, now)\n"
            "                        and not acct.model_guard_blocked(model))\n"
        )
        if old_usable not in slow:
            raise SystemExit("wb_codearts.py 慢速模式可用性冲突形状已变化，需人工处理")
        slow = slow.replace(old_usable, new_usable, 1)
        return pinned + rotation.rstrip("\n") + "\n" + slow
    if ("model_guard_blocked" in ours and "_eff_max_concurrent" in theirs
            and "acct.active_concurrent >= acct.max_concurrent" in ours):
        out = ours.replace(
            "                and acct.active_concurrent >= acct.max_concurrent]\n",
            "                and acct.active_concurrent >= self._eff_max_concurrent(acct, slow)]\n",
            1,
        )
        if out != ours:
            return out
    # v2.8.8：上游新增 _state_io_lock（快照与写盘同锁）与 _lifecycle_lock /
    # 分段加锁的 add()/remove()，同时新增 _adopt_newer_disk_auth 与不确定退避。
    # 本地仍保留 next_checkin_at/credits 快照、轮播名单同步、跨进程刷新锁。
    if "_state_io_lock" in theirs and "credits_remain" in ours:
        out = theirs.replace(
            '                    "checkin": acct.checkin,\n',
            '                    "checkin": acct.checkin,\n'
            '                    "next_checkin_at": acct.next_checkin_at,\n',
            1,
        )
        out = out.replace(
            "                })\n",
            '                    "credits_remain": acct._credit_remain,\n'
            '                    "credits_at": acct._credit_at,\n'
            "                })\n",
            1,
        )
        if '"next_checkin_at"' not in out or '"credits_remain"' not in out:
            raise SystemExit("wb_codearts.py 状态快照冲突形状已变化，需人工处理")
        return out
    if "_lifecycle_lock" in theirs and "add_account_to_rotation_keys" in ours:
        old_new = (
            "            if existing is None:\n"
            "                self.save_state()\n"
            "                self.apply_proxy_slots()\n"
            "                return acct\n"
        )
        new_new = (
            "            if existing is None:\n"
            "                self.save_state()\n"
            "                self.apply_proxy_slots()\n"
            "                try:\n"
            "                    wb_settings.add_account_to_rotation_keys(\n"
            '                        self.accounts_dir, acct.uid, "codearts")\n'
            "                except Exception:\n"
            "                    # 设置文件坏了不能反过来阻断一次有效登录/导入。\n"
            "                    pass\n"
            "                return acct\n"
        )
        if old_new not in theirs:
            raise SystemExit("wb_codearts.py 新增账号冲突形状已变化，需人工处理")
        out = theirs.replace(old_new, new_new, 1)
        old_remove = (
            "            delete_auth(self.accounts_dir, uid)\n"
            "            self.save_state()\n"
            "            return True\n"
        )
        new_remove = (
            "            delete_auth(self.accounts_dir, uid)\n"
            "            self.save_state()\n"
            "            try:\n"
            "                wb_settings.remove_account_from_rotation_keys(self.accounts_dir, uid)\n"
            "            except Exception:\n"
            "                pass\n"
            "            return True\n"
        )
        if old_remove not in out:
            raise SystemExit("wb_codearts.py 删除账号冲突形状已变化，需人工处理")
        return out.replace(old_remove, new_remove, 1)
    if "def _refresh_file_lock" in ours and "def _adopt_newer_disk_auth" in theirs:
        # 上游新增「采纳磁盘上更新的凭证」助手；本地的跨进程文件锁与
        # _read_auth_file 助手照旧保留，两个函数块都留。
        return ours.rstrip("\n") + "\n\n\n" + theirs.lstrip("\n")
    if "with _refresh_file_lock(acct):" in ours and "_refresh_uncertain_rt" in theirs:
        # 上游重写了 _ensure_token 的刷新失败分类与不确定退避（锁外记失败）。
        # 在它的锁体内再包一层本地的跨进程文件锁，并在拿锁后重读磁盘：
        # 另一个进程刚换过凭证就直接复用。上游的函数体整体多缩进一级。
        marker = "    # 走出 _refresh_lock 后才调用 note_auth_failure"
        index = theirs.find(marker)
        if index < 0:
            raise SystemExit("wb_codearts.py _ensure_token 冲突形状已变化，需人工处理")
        body = theirs[:index]
        tail = theirs[index:]
        indented = "".join(
            ("    " + line) if line.strip() else line
            for line in body.splitlines(keepends=True)
        )
        disk_read = (
            "            # 另一个进程可能刚刷新过：拿锁后先重读磁盘，已换过就直接用。\n"
            "            disk = _read_auth_file(acct)\n"
            '            if disk and (disk.get("cloud_dragon_token") != acct.auth.get("cloud_dragon_token")\n'
            '                         or disk.get("refresh_token") != acct.auth.get("refresh_token")):\n'
            "                acct.auth.update(disk)\n"
            '                if (failed_token and acct.auth.get("cloud_dragon_token") != failed_token\n'
            "                        and not acct.expired()):\n"
            "                    return False\n"
            "                if not force and not acct.expiring_soon() and not acct.expired():\n"
            "                    return False\n"
        )
        return "        with _refresh_file_lock(acct):\n" + disk_read + indented + tail
    if "@contextlib.contextmanager" in ours and "strict_refresh=False" in theirs:
        lock_line = '    folder = os.path.join(accounts_path(acct.pool.accounts_dir), ".locks")\n'
        if lock_line not in ours:
            raise SystemExit("wb_codearts.py 跨进程锁冲突形状已变化，需人工处理")
        # 上游新增的 keepalive 单测用 mock 账号（pool.accounts_dir 也是 Mock）；
        # 没有真实账号目录时没有跨进程文件可锁，直接放行，真实账号照常加锁。
        out = ours.replace(
            lock_line,
            '    directory = getattr(getattr(acct, "pool", None), "accounts_dir", None)\n'
            "    if not isinstance(directory, (str, bytes, os.PathLike)):\n"
            "        # 没有真实账号目录的账号替身（单元测试的 mock）无文件可锁。\n"
            "        yield\n"
            "        return\n"
            '    folder = os.path.join(accounts_path(directory), ".locks")\n',
            1,
        )
        old_read = (
            "def _read_auth_file(acct):\n"
            '    path = acct.auth.get("_path") or os.path.join(\n'
            "        accounts_path(acct.pool.accounts_dir), _auth_filename(acct.uid))\n"
            "    try:\n"
        )
        new_read = (
            "def _read_auth_file(acct):\n"
            "    try:\n"
            '        path = acct.auth.get("_path") or os.path.join(\n'
            "            accounts_path(acct.pool.accounts_dir), _auth_filename(acct.uid))\n"
        )
        if old_read not in out:
            raise SystemExit("wb_codearts.py _read_auth_file 冲突形状已变化，需人工处理")
        out = out.replace(old_read, new_read, 1)
        old_sig = "def _ensure_token(acct, force=False, failed_token=None):\n"
        if old_sig not in out:
            raise SystemExit("wb_codearts.py _ensure_token 签名冲突形状已变化，需人工处理")
        return out.replace(old_sig, theirs.strip() + "\n", 1)
    if "with _refresh_file_lock(acct):" in ours and "return True" in theirs:
        # 以上游的返回值约定（True=本次刷新成功）为骨架，保留本地拿文件锁后
        # 重读磁盘、发现别的进程已换过 token 就直接复用的逻辑。
        out = ours.replace("            return\n", "            return False\n", 1)
        if out.count("                    return\n") != 2:
            raise SystemExit("wb_codearts.py 跨进程复用分支形状已变化，需人工处理")
        out = out.replace("                    return\n", "                    return True\n")
        old_tail = (
            "            except CodeArtsError:\n"
            "                if force or acct.expired():\n"
            "                    raise\n"
            "                return\n"
            "            acct.update_auth(token)\n"
        )
        new_tail = (
            "            except CodeArtsError:\n"
            "                if force or strict_refresh or acct.expired():\n"
            "                    raise\n"
            "                return False\n"
            "            acct.update_auth(token)\n"
            "            return True\n"
        )
        if old_tail not in out:
            raise SystemExit("wb_codearts.py 刷新失败分支形状已变化，需人工处理")
        return out.replace(old_tail, new_tail, 1)
    if ("if self.cool_until <= time.time():" in theirs
            and "self.pool.save_state()" in ours
            and "self.last_error" in ours):
        # v2.9.0：上游只在冷却结束后清 last_error；本地新加的「清认证标记后
        # 立刻落盘」save_state 保留在 if not manual_disabled 块之后。
        return theirs + "        self.pool.save_state()\n"
    if "credit_exhausted_streak" in theirs and "credits_remain" in ours:
        # v2.9.0：上游加载 credit_exhausted_streak；本地加载余额快照。两边都留。
        return ours + theirs
    if ("acct.mark_credit_exhausted()" in ours
            and "base = float(pool.config.get(" in theirs):
        # v2.9.0：上游把积分耗尽改成指数退避；本地先标记零额度快照再走同一退避。
        head = "                acct.mark_credit_exhausted()\n"
        if head not in ours:
            raise SystemExit("wb_codearts.py CREDIT_EXHAUSTED 冲突形状已变化，需人工处理")
        return head + theirs
    if "limit_reasons = []" in ours and "credit_cooled_until = []" in theirs:
        # v2.9.0：上游新增积分冷却统计；本地保留限额原因列表。
        return ours + theirs
    if ("wb_outlet_limits.guard_reason(acct, model)" in ours
            and not theirs.strip()):
        # v2.9.0：上游把 cool_until 分支移到 model_usable 之后；本地限额分支
        # 插在 needs_relogin 之后、model_usable 之前。只留本地限额块，旧的
        # cool_until 分支由上游的新位置接住。
        start = ours.index("        elif wb_outlet_limits.guard_reason(acct, model):")
        return ours[start:]
    raise SystemExit("wb_codearts.py 冲突形状已变化，需人工处理")


def _merge_catalog_metadata_conflict(ours, theirs):
    """catalog_metadata.go：上游按 realm 限定 glm-5.3-flash 的视觉修正。"""
    # 上游新增 realm 参数后，cn/intl 才改纯文本，QuWork 与 CodeArts 都不再被
    # 误伤（本地原先靠 meta["quwork"] 标记达到同一效果）。
    if "switch strings.ToLower(strings.TrimSpace(realm))" in theirs and '"cn", "intl"' in theirs:
        return theirs
    raise SystemExit("catalog_metadata.go 冲突形状已变化，需人工处理")


def _merge_dispatch_conflict(ours, theirs):
    """dispatch.go：上游重写会话亲和注释，本地保留轮播账号名单的拷贝。"""
    if ("AccountMode" in ours and "RotationAccounts" in ours
            and "func (k Key) AllowsAccount" in ours
            and "PoolScope" in theirs and "type Account struct" in theirs):
        # v2.9.7：上游给 Key/Account 新增 PoolScope；冲突块从 Key 字段开始
        # （type Key struct { 是块外公共行）。本地 Key 保留 AccountMode /
        # RotationAccounts 与 AllowsAccount 方法，Account 采用上游新结构。
        key_end = ours.index("\n}\n") + len("\n}\n")
        key_block = ours[:key_end]
        if "PoolScope" not in key_block:
            anchor = re.search(r'(?m)^\tRealm\s+string\s+`json:"realm"`\n', key_block)
            if not anchor:
                raise SystemExit("dispatch.go Key.Realm 锚点已变化，需人工处理")
            pool_line = '\tPoolScope        string   `json:"pool_scope,omitempty"`\n'
            key_block = key_block[:anchor.end()] + pool_line + key_block[anchor.end():]
        allows_start = ours.index("// AllowsAccount reports")
        account_start = ours.index("type Account struct {", allows_start)
        # Account 同样以上游新增 PoolScope、本地结构已 gofmt 对齐为准，避免把
        # 上游未格式化的整块字段对齐带进合并结果。
        account_block = ours[account_start:]
        if "PoolScope" not in account_block:
            anchor = re.search(r'(?m)^\tRealm\s+string\s+`json:"realm"`\n', account_block)
            if not anchor:
                raise SystemExit("dispatch.go Account.Realm 锚点已变化，需人工处理")
            pool_line = '\tPoolScope   string            `json:"pool_scope,omitempty"`\n'
            account_block = account_block[:anchor.end()] + pool_line + account_block[anchor.end():]
        return key_block + ours[key_end:account_start] + account_block
    if ("rotation []string" in ours and "slow ...SlowModeConfig" in theirs
            and "pickSlow" in theirs):
        # v2.9.6：上游新增慢速模式并改 pick 为变参；本地保留 rotation 形参。
        # 慢速模式在无轮播时接管；有轮播时仍走轮播路径（但应用慢速并发上限，
        # 由 ensure_dispatch_rotation_slow_mode 合并后重放）。
        return (
            "func (p *Pool) pick(accounts []Account, in Input, id sessionID, limit int, now time.Time, available bool, rotation []string, slow ...SlowModeConfig) (*Account, time.Duration, bool) {\n"
            "\tif len(slow) > 0 && slow[0].Active(in.Realm) && rotation == nil {\n"
            "\t\treturn p.pickSlow(accounts, in, id, limit, now, available, slow[0])\n"
            "\t}\n"
        )
    if ("selected, wake, eligible := p.pick(" in ours
            and "cfg.SlowMode" in theirs and "rotation)" in ours):
        # v2.9.6：调用点同时传本地轮播名单与上游慢速模式配置。
        out = ours.replace(", rotation)", ", rotation, cfg.SlowMode)")
        if out != ours:
            return out
    if ("k.RotationAccounts = slices.Clone(k.RotationAccounts)" in ours
            and "session key" in theirs):
        return "\tk.RotationAccounts = slices.Clone(k.RotationAccounts)\n" + theirs
    if ("!k.AllowsAccount(a.UID) || !allows(a.Models, in.Model)" in ours
            and "!a.AllowsModel(in.Model)" in theirs):
        # v2.9.4：本地轮播账号限制 AllowsAccount 与上游新增的账号级
        # AllowsModel（含未列明聊天模型兜底）并存，两边都要。
        return "\t\tif !k.AllowsAccount(a.UID) || !a.AllowsModel(in.Model) {\n"
    raise SystemExit("dispatch.go 冲突形状已变化，需人工处理")


def _merge_wb_management_accounts_conflict(ours, theirs):
    """wb_management_accounts.py：本地 realm 登记表导入与上游 wb_raccoon 导入并存。"""
    lines = [line for line in (ours + theirs).splitlines() if line.strip()]
    if (lines
            and all(line.startswith("import ") for line in lines)
            and any("wb_realm_registry" in line for line in lines)
            and any("wb_raccoon" in line for line in lines)):
        # 两条导入都在文件顶部的 wb_pool_scope 之后、wb_settings 之前，按字母序
        # 排好；不能只取一侧，否则不是丢了本地出口登记就是丢了上游槽位计数。
        return "\n".join(sorted(lines)) + "\n"
    raise SystemExit("wb_management_accounts.py 冲突形状已变化，需人工处理")


def _merge_wb_management_pool_conflict(ours, theirs):
    """wb_management_pool.py：上游补 Raccoon 槽位计数，本地补 QuWork，两者都留。"""
    if "wb_quwork.pool_for(" in ours and "wb_raccoon.pool_for(" in theirs:
        # 第一处：两边在同一个 try 里各加了一个 for 头，后面的共享正文与 except
        # 只有一份。先用上游 Raccoon 块闭合它自己的 try，再开一个本地 QuWork 的
        # try，让后面的共享正文/except 接在 QuWork 上。
        if not theirs.rstrip().endswith(":"):
            raise SystemExit("wb_management_pool.py Raccoon 计数冲突形状已变化，需人工处理")
        return (
            theirs.rstrip("\n") + "\n"
            "            slot_id = account.proxy_slot\n"
            "            if slot_id and not account.disabled:\n"
            "                counts[slot_id] = counts.get(slot_id, 0) + 1\n"
            "    except Exception:\n"
            "        pass\n"
            "    try:\n"
            + ours
        )
    if "QuWork is optional too" in ours and not theirs.strip():
        # 第二处：QuWork 的 except 注释只能留本地这一行。
        return ours
    raise SystemExit("wb_management_pool.py 冲突形状已变化，需人工处理")


def _merge_checkin_state_conflict(ours, theirs):
    """tests/_test_checkin_state.py：两边都把写死的日期换成动态 today。

    本地在 account.realm 后取 today 并用字符串拼接，上游在测试开头 import
    wb_time 后用 f-string。语义相同，冲突块保留本地写法；非冲突区多出来的
    上游 today 取值由 ensure_checkin_state_today() 合并后清掉。
    """
    if "today + " in ours and 'f"{today}' in theirs:
        return ours
    raise SystemExit("tests/_test_checkin_state.py 冲突形状已变化，需人工处理")


def _merge_dashboard_conflict(ours, theirs):
    """dashboard.html：上游 rc-v2 总览卡片 + 本地 QuWork 卡片与刷新联动。"""
    if ("✓ 全部出口合并模型目录" in ours
            and "✓ 全部出口合并模型目录 · 当前共" in theirs
            and "QuWork，按模型 ID 去重" in ours):
        # v2.9.7：上游把总览横幅改成单行省略布局，本地保留标题里的 QuWork。
        upstream_title = "国际版 / 国内版 / 华为云（CodeArts）/ 小浣熊（Raccoon），按模型 ID 去重。"
        local_title = "国际版 / 国内版 / 华为云（CodeArts）/ 小浣熊（Raccoon）/ QuWork，按模型 ID 去重。"
        if upstream_title not in theirs or local_title not in ours:
            raise SystemExit("dashboard.html 合并目录横幅冲突形状已变化，需人工处理")
        return theirs.replace(upstream_title, local_title, 1)
    if ("const realmChoices = realmKeyChoices(row.realm);" in ours
            and "const scopeVal = row.pool_scope || '';" in theirs):
        # v2.9.7：上游按 pool_scope 禁用非对话出口选项；本地保留 REALM_META
        # 驱动的 realmKeyChoices（QuWork 等出口与顺序）。
        marker = "      const scopeVal = row.pool_scope || '';"
        if "disabledAttr" not in theirs:
            raise SystemExit("dashboard.html Key 出口选项冲突形状已变化，需人工处理")
        return "      const realmChoices = realmKeyChoices(row.realm);\n" + theirs[theirs.index(marker):]
    if ("overview-default-exit-layout" in ours
            and "routingCenterStyles" in theirs):
        # v2.9.6：上游新增路由调度页样式；本地保留总览五出口布局样式。
        # 公共 </style> 只闭合后一个 style，这里先闭合本地 style。
        return ours.rstrip("\n") + "\n</style>\n" + theirs
    if ("提前 余量 early margin" in ours
            and 'data-cat="stability"' in theirs
            and 'data-setting-keywords="model_fallback 6004 降级链 限流映射 fallback"' in theirs):
        # v2.9.6：上游把设置区块归到 stability 分类；保留本地提前切换余量的
        # 搜索关键词，同时保证 data-cat 与 data-settings-group 一致。
        return theirs.replace(
            'data-setting-keywords="model_fallback 6004 降级链 限流映射 fallback"',
            'data-setting-keywords="model_fallback 6004 降级链 限流映射 fallback 提前 余量 early margin"',
            1,
        )
    if "overview: '总览'" in ours and "routing: '路由调度'" in theirs:
        # v2.9.6：上游新增媒体/路由调度导航；本地保留总览入口。
        out = theirs.replace(
            "      gateway: '网关'",
            "      overview: '总览', gateway: '网关'",
            1,
        )
        if "overview: '总览'" in out and "routing: '路由调度'" in out:
            return out
    if ('id="nextSettingsCount"' in ours
            and "data-settings-summary" in theirs
            and "navHead.innerHTML" in ours):
        # v2.9.6：上游改用动态汇总占位；保留本地 id，供旧测试与脚本引用。
        return (
            "    navHead.innerHTML = '<span>设置导航</span>"
            '<small id="nextSettingsCount" data-settings-summary data-no-i18n></small>\';\n'
        )
    if ("nextSettingsCount" in ours and "data-settings-summary" in theirs
            and "var total = 0;" in theirs):
        # v2.9.6：采用上游按语言动态拼接的总数汇总；保留本地 nextSettingsCount
        # 兜底分支（旧 DOM / 旧测试仍引用），并删掉重复的 total 重新统计。
        duplicate = (
            "    var total = 0;\n"
            "    for(var gk in counts){ if(Object.prototype.hasOwnProperty.call(counts, gk)) total += counts[gk]; }\n"
        )
        if duplicate not in theirs:
            raise SystemExit("dashboard.html 设置汇总冲突形状已变化，需人工处理")
        body = theirs.replace(duplicate, "", 1).rstrip("\n")
        if not body.endswith("    }"):
            raise SystemExit("dashboard.html 设置汇总闭合形状已变化，需人工处理")
        prefix = body[:-len("    }")].rstrip("\n")
        return (
            "    // 总数不再写死：设置项会增减，页面上方的小字必须跟着真实可见项数走。\n"
            + prefix
            + "\n    } else {\n"
            "      var headCount = document.getElementById('nextSettingsCount');\n"
            "      if(headCount) setTextOnce(headCount, '7 个分组 · ' + total + ' 项');\n"
            "    }\n"
        )
    if "settings-subpanel" in theirs and "轮播模式的 API Key 也生效" in ours:
        # v2.9.2：上游把临期优先区改成 details + settings-subpanel 折叠布局。
        # 采用上游新布局，但保留本地「轮播模式的 API Key 也生效」这句说明
        # （词典键也随之保持一致）。
        local_sentence = (
            "轮播模式的 API Key 也生效，但只在其轮播名单内优先，"
            "今日候选耗尽或不可用时回到名单原顺序。"
        )
        plain = "今日临期池耗尽或不可用时自动回退正常路由。默认关闭。"
        if local_sentence not in ours or plain not in theirs:
            raise SystemExit("dashboard.html 临期设置冲突形状已变化，需人工处理")
        return theirs.replace(
            plain,
            "今日临期池耗尽或不可用时自动回退正常路由。"
            + local_sentence
            + "默认关闭。",
            1,
        )
    if "settings-section-divider" in theirs and "worker-mode-head" in ours:
        # v2.9.2：上游把 worker 设置区的内联样式改成 settings-* 语义类，
        # 与本地 worker-mode-* 是同一处样式重构；采用上游统一后的标记。
        return theirs
    if "settings-worker-custom" in theirs and "worker-custom-row" in ours:
        return theirs
    if "settings-worker-monitor" in theirs and 'id="workerMonitor"' in ours:
        return theirs
    if "free_cap_early_margin_m: earlyMargin" in ours and "policy_pending" in theirs:
        # 上游把模型降级链保存改成看返回的 policy_pending 再提示；本地仍把
        # free_cap_early_margin_m 一起提交。把本地的多行调用嵌回上游结构。
        end = ours.index("    });\n") + len("    });\n")
        call = ours[:end].replace("    await postJSON", "    const r = await postJSON", 1)
        old_call = ("    const r = await postJSON('/settings/save', "
                    "{model_fallback: {enabled, auto_chain, chains}});\n")
        if old_call not in theirs:
            raise SystemExit("dashboard.html 模型降级链保存冲突形状已变化，需人工处理")
        return theirs.replace(old_call, call, 1)
    if "_modelsLoadedRealm" in theirs and "loadSettings(false, {deferSecondary: true})" in ours:
        # 上游给 gateway 页补了「切出口时重载模型」；本地保留切回 API Key
        # 管理页时重拉 /settings 的块。两边各留，上游 gateway 块原样接在后面。
        head, sep, _rest = ours.partition("  if(tab === 'gateway'")
        if not sep:
            raise SystemExit("dashboard.html gateway 页切换冲突形状已变化，需人工处理")
        return head + theirs
    if 'const tQw = document.getElementById("tabQuwork");' in ours and "rc-v2" in theirs:
        return '  const tQw = document.getElementById("tabQuwork");\n' + theirs
    if "vbIntl" in ours and not theirs.strip():
        # 上游删掉了四张卡片的「当前视图」文字徽标，改为 active 样式；QuWork
        # 卡片保留本地徽标元素（本地 UI 测试钉着它），无效的旧四张徽标 JS 去掉。
        out = ours.replace(
            'tQw.className = "realm-card" + (isQuworkView ? " active" : "");',
            'tQw.className = "realm-card rc-v2" + (isQuworkView ? " active" : "");',
            1,
        )
        removed = ("vbIntl", "vbCn", "vbCa", "vbRac")
        kept = []
        for line in out.splitlines(keepends=True):
            if any(name in line for name in removed):
                continue
            kept.append(line)
        out = "".join(kept)
        if "vbQw" not in out or "realm-card rc-v2" not in out:
            raise SystemExit("dashboard.html 视图卡片冲突形状已变化，需人工处理")
        return out
    if "enabledRealms.includes(r)" in theirs and "quwork" in ours:
        merged = theirs.replace(
            '(r === "raccoon" && isRaccoonView));',
            '(r === "raccoon" && isRaccoonView) || (r === "quwork" && isQuworkView));',
            1,
        )
        if merged == theirs or '(r === "quwork" && isQuworkView)' not in merged:
            raise SystemExit("dashboard.html 视图切换冲突形状已变化，需人工处理")
        # 上游测试用 200 字符跨度钉住 enabled → btn.hidden；加了 QuWork 条件后
        # active 那行变长，把 btn.hidden 提到 active 之前，语义不变。
        active = re.search(r"^      const active = enabled && .*\n", merged, re.M)
        if not active:
            raise SystemExit("dashboard.html 视图切换 active 行形状已变化，需人工处理")
        old = (
            "      const enabled = enabledRealms.includes(r);\n"
            + active.group(0)
            + "      btn.hidden = !enabled;\n"
        )
        new = (
            "      const enabled = enabledRealms.includes(r);\n"
            "      btn.hidden = !enabled;\n"
            + active.group(0)
        )
        if old not in merged:
            raise SystemExit("dashboard.html 视图切换赋值顺序已变化，需人工处理")
        return merged.replace(old, new, 1)
    if "elRacKey" in ours and "elRacKey" in theirs:
        rest = ours.split("\n", 1)[1]
        rest = rest.replace("qwKeys + ' 个 Key'", "qwKeys + ' 个'")
        return theirs + rest
    if "loadSettings(false, {deferSecondary: true})" in ours and "runModelResize" in theirs:
        # 两边各加了一个 if 块；冲突块后面的公共 } 归上游块，本地块在这里补回。
        return ours + "  }\n" + theirs
    if "quwork: {" in ours and "models: {" in theirs:
        marker = "  };\n  var lastResizedAt"
        if marker not in ours or marker not in theirs:
            raise SystemExit("dashboard.html 列宽通道冲突形状已变化，需人工处理")
        ours_body = ours.split(marker, 1)[0].rstrip("\n")
        theirs_body = theirs.split(marker, 1)[0].lstrip("\n").rstrip("\n")
        return (
            ours_body
            + ",\n"
            + theirs_body
            + "\n  };\n"
            + "  var lastResizedAt = { wb: 0, raccoon: 0, codearts: 0, quwork: 0, models: 0 };\n"
        )
    if ('data-task-outlet-block="intl cn"' in ours
            and 'class="dt-card dt-card-master"' in theirs):
        # v2.9.0 把每日任务重排成三张 dt-card：以上游新布局为骨架，保留本地
        # 自动化出口页签依赖的 data-task-outlet-block 标记（外层 intl cn，
        # 国际版卡片 intl，国内版卡片在下一个冲突块处理）。
        out = theirs.replace(
            '<section id="sectionDailyTasks" style="margin-bottom:24px">',
            '<section id="sectionDailyTasks" data-task-outlet-block="intl cn" style="margin-bottom:24px">',
            1,
        ).replace(
            '<div class="dt-card dt-card-intl">',
            '<div class="dt-card dt-card-intl" data-task-outlet-block="intl">',
            1,
        )
        if ('data-task-outlet-block="intl cn"' not in out
                or 'data-task-outlet-block="intl"' not in out):
            raise SystemExit("dashboard.html 每日任务卡片出口标记冲突形状已变化，需人工处理")
        return out
    if "setIntlCheckinDelayMin" in ours and 'class="dt-intl-grid"' in theirs:
        # v2.9.0 把国际版每日签到卡片重排为 dt-intl-grid。本地新增的国际版
        # 签到节奏输入（单独写 checkin_stagger.intl）放进第二个子卡，跟在
        # 上游新帮助文案之后；不新增 dt-card，保持三张卡片。
        anchor = '          <div class="tw-help" style="margin:0">默认开启。调度器在签到时段自动领取，关闭后仍可手动补签。</div>\n'
        if anchor not in theirs:
            raise SystemExit("dashboard.html 国际版签到卡片锚点已变化，需人工处理")
        block = (
            '          <div class="tw-form-actions" style="flex-wrap:wrap;gap:10px;align-items:center">\n'
            '            <label class="tw-check-row">\n'
            '              <span>账号间签到随机延时</span>\n'
            '              <input type="number" id="setIntlCheckinDelayMin" min="0" max="300" step="1" class="tw-control-compact tw-input-90" style="width:68px">\n'
            '              <span>~</span>\n'
            '              <input type="number" id="setIntlCheckinDelayMax" min="0" max="600" step="1" class="tw-control-compact tw-input-90" style="width:68px">\n'
            '              <span>s</span>\n'
            '            </label>\n'
            '            <label class="tw-check-row">\n'
            '              <span>定时整点错峰窗口</span>\n'
            '              <input type="number" id="setIntlCheckinJitterMinutes" min="0" max="59" step="1" class="tw-control-compact tw-input-90" style="width:68px">\n'
            '              <span>m</span>\n'
            '            </label>\n'
            '            <button class="sec" onclick="saveIntlCheckinStagger(this)">保存签到节奏</button>\n'
            '          </div>\n'
        )
        return theirs.replace(anchor, anchor + block, 1)
    if ('data-task-outlet-block="cn"' in ours and 'tw-separator' in ours
            and '<div class="dt-card dt-card-cn">' in theirs):
        # v2.9.0 国内版每日福利卡片改名 dt-card-cn，保留本地出口页签标记。
        out = theirs.replace(
            '<div class="dt-card dt-card-cn">',
            '<div class="dt-card dt-card-cn" data-task-outlet-block="cn">',
            1,
        )
        if 'data-task-outlet-block="cn"' not in out:
            raise SystemExit("dashboard.html 国内版每日福利卡片出口标记冲突形状已变化，需人工处理")
        return out
    if "realmTagMap[m.realm]" in theirs and "realmShortLabel(m.realm)" in ours:
        # v2.9.0 新增 model-realm-tag / model-realm-mobile 两处徽标；本地已把
        # 展示名统一到 REALM_META 的 realmShortLabel（realmTagMap 已删除）。
        out = theirs.replace("realmTagMap[m.realm] || m.realm", "realmShortLabel(m.realm)")
        if "realmTagMap" in out:
            raise SystemExit("dashboard.html 模型出口徽标冲突形状已变化，需人工处理")
        return out
    if '"轮播模式": "輪播模式"' in ours and '"新登预热后置"' in theirs:
        # v2.9.0 的繁体词典新增登录身份/预热词条，本地新增轮播与提前切换余量
        # 词条；两组键不重叠，两边都留。上游块最后一行没有逗号（原对象末项），
        # 拼上本地块时必须补一个，否则对象字面量直接语法错误。
        head = theirs.rstrip("\n")
        if not head.rstrip().endswith(","):
            head += ","
        return head + "\n" + ours.rstrip("\n") + "\n"
    raise SystemExit("dashboard.html 冲突形状已变化，需人工处理")


def _merge_wb_scheduler_conflict(ours, theirs):
    """wb_scheduler.py：上游把保活刷新改为 prepare_refresh 单飞，本地给暂停间隔传 realm。"""
    if ("_pause_if_needed(acct_touched, acc.realm)" in ours
            and "if renew():" in theirs
            and "_pause_if_needed(acct_touched)" in theirs):
        out = theirs.replace(
            "_pause_if_needed(acct_touched)",
            "_pause_if_needed(acct_touched, acc.realm)",
        )
        if "acc.realm" in out and "if renew():" in out:
            return out
    raise SystemExit("wb_scheduler.py 冲突形状已变化，需人工处理")


def _merge_disk_providers_chat_conflict(ours, theirs):
    """disk_providers_chat.go：本地 switch 多出口与上游 CodeArts 默认并发 1 并存。"""
    if ("switch realm {" in ours and 'case "codearts":' in ours
            and "c.maxConcurrent = 1" in theirs):
        out = ours.replace(
            'case "codearts":\n',
            'case "codearts":\n\t\tc.maxConcurrent = 1\n',
            1,
        )
        if out != ours:
            return out
    raise SystemExit("disk_providers_chat.go 冲突形状已变化，需人工处理")


def _merge_disk_settings_schedule_conflict(ours, theirs):
    """disk_settings_schedule.go：两边都固定北京时间日界；保留本地注释与上游 CST 命名。"""
    if "beijing := time.FixedZone" in ours and "cst := time.FixedZone" in theirs:
        comments = "\n".join(
            line for line in ours.splitlines() if line.lstrip().startswith("//")
        )
        if comments and comments not in theirs:
            return comments + "\n" + theirs
        return theirs
    raise SystemExit("disk_settings_schedule.go 冲突形状已变化，需人工处理")


def _merge_gateway_routing_conflict(ours, theirs):
    """gateway routing.go：上游 unlisted 模型优先 default 出口，本地候选顺序末尾保留 quwork。"""
    if ("if unlisted && supported[p.Default]" in theirs
            and '"codearts", "raccoon")' in theirs):
        out = theirs.replace(
            '"codearts", "raccoon")',
            '"codearts", "raccoon", "quwork")',
        )
        if "quwork" in out and out != theirs:
            return out
    raise SystemExit("gateway/cmd/wb-gateway/routing.go 冲突形状已变化，需人工处理")


def _merge_dispatch_routing_conflict(ours, theirs):
    """dispatch/routing.go：本地 Key.AllowsModel 与上游 ServesUnlisted 并存。"""
    if ("func (k Key) AllowsModel(model string) bool" in ours
            and "func (k Key) ServesUnlisted(" in theirs):
        marker = "// AllowsModel 对齐 dispatch"
        if marker in ours:
            # 上游已在 dispatch.go 定义了更完整的 Account.AllowsModel（含
            # AllowUnlistedChat），本地在 routing.go 的旧重复定义必须删掉，
            # 否则 Go 编译报重复方法。
            ours = ours.split(marker)[0].rstrip("\n") + "\n"
        old = ("\t\tlen(k.Accounts) > 0 && !slices.Contains(k.Accounts, a.UID) ||\n"
               "\t\t!a.AllowsModel(model) {")
        new = ("\t\t!k.AllowsAccount(a.UID) ||\n"
               "\t\t!a.AllowsModel(model) {")
        if old not in theirs:
            raise SystemExit("dispatch/routing.go ServesUnlisted 账号限制形状已变化，需人工处理")
        theirs = theirs.replace(old, new, 1)
        if "slices." in theirs:
            raise SystemExit("dispatch/routing.go 仍引用 slices，需人工处理")
        return ours.rstrip("\n") + "\n\n" + theirs
    raise SystemExit("gateway/internal/dispatch/routing.go 冲突形状已变化，需人工处理")


def _merge_portable_conflict(ours, theirs):
    """release/portable.txt：本地新增模块与上游新增模块都保留，去重并保持两侧顺序。"""
    lines = []
    for part in (ours, theirs):
        for line in part.splitlines():
            line = line.strip()
            if line and line not in lines:
                lines.append(line)
    if not lines or any(line.startswith(("#", "<<<<<<<")) for line in lines):
        raise SystemExit("release/portable.txt 冲突形状已变化，需人工处理")
    return "\n".join(lines) + "\n"


def _merge_wb_classic_upstream_conflict(ours, theirs):
    """v2.9.6：上游允许调用方禁止内部模型降级，本地保留免费额度早切余量。"""
    marker = "    try:\n        early_margin_m = int(\n"
    if ("free_cap_early_margin_m" in ours
            and "allow_model_fallback" in theirs
            and marker in ours
            and 'fb_enabled = bool(fb_cfg.get("enabled")) and allow_model_fallback' in theirs):
        return theirs.rstrip("\n") + "\n" + ours[ours.index(marker):]
    raise SystemExit("wb_classic_upstream.py 冲突形状已变化，需人工处理")


def _merge_wb_management_settings_conflict(ours, theirs):
    """v2.9.6：路由中心字段/保存与本地 QuWork 导入、早切余量字段/保存并存。"""
    if "import wb_quwork" in ours and "import wb_routing_order" in theirs:
        lines = sorted({
            line for line in (ours + "\n" + theirs).splitlines() if line.strip()
        })
        if not lines or any(not line.startswith("import ") for line in lines):
            raise SystemExit("wb_management_settings.py 导入冲突形状已变化，需人工处理")
        return "\n".join(lines) + "\n"
    if ('"free_cap_early_margin_m": wb_settings.free_cap_early_margin_m(' in ours
            and '"routing": wb_settings.routing_config(' in theirs):
        return ours.rstrip("\n") + "\n" + theirs
    if ('if "free_cap_early_margin_m" in payload:' in ours
            and 'if "routing" in payload:' in theirs):
        return ours.rstrip("\n") + "\n" + theirs
    raise SystemExit("wb_management_settings.py 冲突形状已变化，需人工处理")


def _merge_wb_raccoon_conflict(ours, theirs):
    """v2.9.6：上游慢速模式/每账号并发上限 + 本地轮播顺序与模型守卫。"""
    if ("rotation_order" in ours and "self._slow_active_uid" in theirs
            and 'slow.get("active")' in theirs):
        pinned = "            pinned_uid = self._slow_active_uid\n"
        slow_marker = '        if slow.get("active"):\n'
        if not theirs.startswith(pinned) or slow_marker not in theirs:
            raise SystemExit("wb_raccoon.py 慢速模式冲突形状已变化，需人工处理")
        if "a.active_concurrent < a.max_concurrent" not in ours:
            raise SystemExit("wb_raccoon.py 轮播并发冲突形状已变化，需人工处理")
        rotation = ours.replace(
            "a.active_concurrent < a.max_concurrent",
            "a.active_concurrent < self._eff_max_concurrent(a, slow)",
            1,
        )
        old_sort = (
            "            pool.sort(key=lambda a: order.get(a.uid, len(order)))\n"
            "            return pool[0]\n"
        )
        new_sort = (
            '            if slow.get("active") and slow.get("prefer_expiring") and len(pool) > 1:\n'
            "                def _exp_key(acct):\n"
            '                    auth = getattr(acct, "auth", None) or {}\n'
            '                    exp_ts = int(auth.get("credit_expire") or 0)\n'
            '                    exp_pts = float(auth.get("credit_expire_points") or 0)\n'
            "                    has_exp = exp_ts > now and exp_pts > 0\n"
            '                    return (0 if has_exp else 1,\n'
            '                            exp_ts if has_exp else float("inf"),\n'
            "                            order.get(acct.uid, len(order)))\n"
            "                pool.sort(key=_exp_key)\n"
            "            else:\n"
            "                pool.sort(key=lambda a: order.get(a.uid, len(order)))\n"
            "            chosen = pool[0]\n"
            '            if slow.get("active"):\n'
            "                with self._lock:\n"
            "                    self._slow_active_uid = chosen.uid\n"
            "            return chosen\n"
        )
        if old_sort not in rotation:
            raise SystemExit("wb_raccoon.py 轮播排序冲突形状已变化，需人工处理")
        rotation = rotation.replace(old_sort, new_sort, 1)
        slow = theirs[theirs.index(slow_marker):]
        old_usable = (
            "                return (acct.uid not in exclude\n"
            "                        and (allowed_accounts is None or acct.uid in allowed_accounts)\n"
            "                        and acct.healthy(now)\n"
            "                        and acct.model_usable(model, now))\n"
        )
        new_usable = (
            "                return (acct.uid not in exclude\n"
            "                        and (allowed_accounts is None or acct.uid in allowed_accounts)\n"
            "                        and acct.healthy(now)\n"
            "                        and acct.model_usable(model, now)\n"
            "                        and not acct.model_guard_blocked(model))\n"
        )
        if old_usable not in slow:
            raise SystemExit("wb_raccoon.py 慢速模式可用性冲突形状已变化，需人工处理")
        slow = slow.replace(old_usable, new_usable, 1)
        return pinned + rotation.rstrip("\n") + "\n" + slow
    if ("model_guard_blocked" in ours and "_eff_max_concurrent" in theirs
            and "a.active_concurrent >= a.max_concurrent" in ours):
        out = ours.replace(
            "            and a.active_concurrent >= a.max_concurrent\n",
            "            and a.active_concurrent >= self._eff_max_concurrent(a, slow)\n",
            1,
        )
        if out != ours:
            return out
    raise SystemExit("wb_raccoon.py 冲突形状已变化，需人工处理")


def _merge_wb_realm_fallback_conflict(ours, theirs):
    """v2.9.6：上游模型链/出口优先与本地出口登记表、QuWork 分支并存。"""
    if "import wb_realm_registry" in ours and "import wb_routing_order" in theirs:
        lines = sorted({
            line for line in (ours + "\n" + theirs).splitlines() if line.strip()
        })
        if not lines or any(not line.startswith("import ") for line in lines):
            raise SystemExit("wb_realm_fallback.py 导入冲突形状已变化，需人工处理")
        return "\n".join(lines) + "\n\n"
    if ("def _open_quwork" in ours and "def _open_realm_first" in theirs
            and "_model_fallback_config" in theirs):
        return theirs.rstrip("\n") + "\n\n\n" + ours.lstrip("\n").rstrip("\n") + "\n"
    raise SystemExit("wb_realm_fallback.py 冲突形状已变化，需人工处理")


def _merge_wb_settings_conflict(ours, theirs):
    """v2.9.6/v2.9.7：导入与 API Key 字段并存，本地轮播字段不能丢。"""
    if "import wb_realm_registry" in ours and "import wb_routing_order" in theirs:
        lines = sorted({
            line for line in (ours + "\n" + theirs).splitlines() if line.strip()
        })
        if not lines or any(not line.startswith("import ") for line in lines):
            raise SystemExit("wb_settings.py 导入冲突形状已变化，需人工处理")
        return "\n".join(lines) + "\n"
    ours_lines = [line.strip() for line in ours.splitlines() if line.strip()]
    theirs_lines = [line.strip() for line in theirs.splitlines() if line.strip()]
    if (ours_lines == ['"account_mode": _clean_account_mode(entry.get("account_mode")),',
                       '"rotation_accounts": _clean_account_refs(entry.get("rotation_accounts")),']
            and theirs_lines == ['"pool_scope": clean_key_pool_scope(entry.get("pool_scope")),']):
        # v2.9.7：上游新增 pool_scope，本地保留轮播账号字段，两者都留。
        return theirs + ours
    if (ours_lines == ['"account_mode": "allow",', '"rotation_accounts": [],']
            and theirs_lines == ['"pool_scope": "",']):
        # v2.9.7：旧版默认 Key 也同时补齐上游 pool_scope 与本地轮播字段。
        return theirs + ours
    raise SystemExit("wb_settings.py 冲突形状已变化，需人工处理")


def _merge_wb_management_http_conflict(ours, theirs):
    """v2.9.7：上游新增 Key 的 pool_scope 字段，本地保留轮播账号模式字段。"""
    ours_lines = [line.strip() for line in ours.splitlines() if line.strip()]
    theirs_lines = [line.strip() for line in theirs.splitlines() if line.strip()]
    if (ours_lines == ['"account_mode": account_mode,',
                       '"rotation_accounts": rotation_accounts,']
            and theirs_lines == ['"pool_scope": pool_scope,']):
        return theirs + ours
    raise SystemExit("wb_management_http.py 冲突形状已变化，需人工处理")


def _merge_disk_settings_keys_conflict(ours, theirs):
    """v2.9.7：上游新增 pool_scope 元数据白名单，本地保留轮播字段白名单。"""
    ours_lines = ours.splitlines(keepends=True)
    theirs_lines = theirs.splitlines(keepends=True)
    if (len(theirs_lines) == 2 and len(ours_lines) == 3
            and theirs_lines[0].startswith('\t\tcase "id", "name", "key", "realm", "pool_scope"')
            and '"account_mode", "rotation_accounts"' in ours_lines[1]
            and ours_lines[2].strip() == '"created_at", "deleted_at":'):
        # 上游第一行（含 pool_scope）保留；本地从第二行起的轮播字段与其余
        # 白名单接在后面，确保两边字段都在且不重复。
        return theirs_lines[0] + ours_lines[1] + ours_lines[2]
    raise SystemExit("disk_settings_keys.go 冲突形状已变化，需人工处理")


CONFLICT_MERGERS = {
    "gateway/cmd/wb-gateway/deep_engine.go": _merge_deep_engine_conflict,
    "tests/_test_expiring_priority.py": _merge_expiring_priority_conflict,
    "backend/wb_accounts.py": _merge_wb_accounts_conflict,
    "backend/wb_codearts.py": _merge_wb_codearts_conflict,
    "frontend/dashboard.html": _merge_dashboard_conflict,
    "gateway/cmd/wb-gateway/catalog_metadata.go": _merge_catalog_metadata_conflict,
    "gateway/internal/dispatch/dispatch.go": _merge_dispatch_conflict,
    "backend/wb_management_accounts.py": _merge_wb_management_accounts_conflict,
    "backend/wb_management_pool.py": _merge_wb_management_pool_conflict,
    "tests/_test_checkin_state.py": _merge_checkin_state_conflict,
    "backend/wb_scheduler.py": _merge_wb_scheduler_conflict,
    "gateway/cmd/wb-gateway/disk_providers_chat.go": _merge_disk_providers_chat_conflict,
    "gateway/cmd/wb-gateway/disk_settings_schedule.go": _merge_disk_settings_schedule_conflict,
    "gateway/cmd/wb-gateway/routing.go": _merge_gateway_routing_conflict,
    "gateway/internal/dispatch/routing.go": _merge_dispatch_routing_conflict,
    "release/portable.txt": _merge_portable_conflict,
    "backend/wb_classic_upstream.py": _merge_wb_classic_upstream_conflict,
    "backend/wb_management_settings.py": _merge_wb_management_settings_conflict,
    "backend/wb_raccoon.py": _merge_wb_raccoon_conflict,
    "backend/wb_realm_fallback.py": _merge_wb_realm_fallback_conflict,
    "backend/wb_settings.py": _merge_wb_settings_conflict,
    "backend/wb_management_http.py": _merge_wb_management_http_conflict,
    "gateway/cmd/wb-gateway/disk_settings_keys.go": _merge_disk_settings_keys_conflict,
}

# 上游 v2.8.6 给 CodeArts 加了 providerTiming，并在 timing == nil 时清零 first。
# 本地 deepWriter.onContent 已经为 Raccoon/QuWork 量到首字，这个语义
# 修正不在冲突块里，必须在合并后无条件重放，否则 QuWork 首字/速度遥测回归。
PROVIDER_FIRST_ELSE_OLD = (
    "\t\t\t\t\tfirst = timing.first\n"
    "\t\t\t\t\tproviderDone = timing.done\n"
    "\t\t\t\t} else {\n"
    "\t\t\t\t\tfirst = 0\n"
    "\t\t\t\t\tproviderDone = time.Time{}\n"
    "\t\t\t\t}\n"
)
PROVIDER_FIRST_ELSE_NEW = (
    "\t\t\t\t\tfirst = timing.first\n"
    "\t\t\t\t\tproviderDone = timing.done\n"
    '\t\t\t\t} else if a.Realm == "raccoon" || a.Realm == "quwork" {\n'
    "\t\t\t\t\t// 本地 deepWriter.onContent 已在首个正文帧回填这些 Provider\n"
    "\t\t\t\t\t// 路径的 first；上游 timing 只覆盖 CodeArts，不能在这里清零。\n"
    "\t\t\t\t\tproviderDone = time.Time{}\n"
    "\t\t\t\t} else {\n"
    "\t\t\t\t\tfirst = 0\n"
    "\t\t\t\t\tproviderDone = time.Time{}\n"
    "\t\t\t\t}\n"
)

# v2.9.0 在 timing != nil 里新增了 truncatedToolCall 记录；本地对
# raccoon/quwork 首字的 else-if 仍要保留，形状随上游一起演进。
PROVIDER_FIRST_ELSE_OLD_V290 = (
    "\t\t\t\t\tfirst = timing.first\n"
    "\t\t\t\t\tproviderDone = timing.done\n"
    '\t\t\t\t\tif timing.truncatedToolCall != "" {\n'
    "\t\t\t\t\t\tproviderTruncated = timing.truncatedToolCall\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t} else {\n"
    "\t\t\t\t\tfirst = 0\n"
    "\t\t\t\t\tproviderDone = time.Time{}\n"
    "\t\t\t\t}\n"
)
PROVIDER_FIRST_ELSE_NEW_V290 = (
    "\t\t\t\t\tfirst = timing.first\n"
    "\t\t\t\t\tproviderDone = timing.done\n"
    '\t\t\t\t\tif timing.truncatedToolCall != "" {\n'
    "\t\t\t\t\t\tproviderTruncated = timing.truncatedToolCall\n"
    "\t\t\t\t\t}\n"
    '\t\t\t\t} else if a.Realm == "raccoon" || a.Realm == "quwork" {\n'
    "\t\t\t\t\t// 本地 deepWriter.onContent 已在首个正文帧回填这些 Provider\n"
    "\t\t\t\t\t// 路径的 first；上游 timing 只覆盖 CodeArts，不能在这里清零。\n"
    "\t\t\t\t\tproviderDone = time.Time{}\n"
    "\t\t\t\t} else {\n"
    "\t\t\t\t\tfirst = 0\n"
    "\t\t\t\t\tproviderDone = time.Time{}\n"
    "\t\t\t\t}\n"
)


def ensure_provider_first_measurement():
    """合并后保留本地 Provider 首字计时；已修过则幂等跳过。"""
    path = "gateway/cmd/wb-gateway/deep_engine.go"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    if PROVIDER_FIRST_ELSE_NEW in text or PROVIDER_FIRST_ELSE_NEW_V290 in text:
        return []
    if "written.onContent = func()" not in text:
        # 本地 deepWriter.onContent 已不存在时无需重放，不阻塞上游后续重构。
        return []
    if PROVIDER_FIRST_ELSE_OLD_V290 in text:
        io.open(path, "w", encoding="utf-8", newline="\n").write(
            text.replace(PROVIDER_FIRST_ELSE_OLD_V290, PROVIDER_FIRST_ELSE_NEW_V290, 1)
        )
        print("  本地语义保留：Provider 首字统计")
        return [path]
    if PROVIDER_FIRST_ELSE_OLD not in text:
        raise SystemExit(
            "deep_engine.go 的 Provider 首字计时语义块已变化，需人工处理"
        )
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        text.replace(PROVIDER_FIRST_ELSE_OLD, PROVIDER_FIRST_ELSE_NEW, 1)
    )
    print("  本地语义保留：Provider 首字统计")
    return [path]


WB_ACCOUNTS_PICK_HEADER = (
    "    def pick(self, realm=None, exclude=None, model=None, page=None, allowed=None,\n"
    "             scope=None):\n"
)
WB_ACCOUNTS_PICK_ALLOWED_PAGE_ANCHOR = (
    "        if allowed is not None:\n"
    "            snapshot = [a for a in snapshot if a.uid in allowed]\n"
    "        if page is not None:\n"
)
WB_ACCOUNTS_ROTATION_PICK_BLOCK = (
    '        rotation = getattr(allowed, "rotation_order", None)\n'
    "        if rotation is not None:\n"
    "            by_uid = {a.uid: a for a in snapshot}\n"
    '            if getattr(self, "expiring_today_first", False):\n'
    "                now_ts = time.time()\n"
    "                today = []\n"
    "                seen = set()\n"
    "                for position, uid in enumerate(rotation):\n"
    "                    if uid in exclude or uid in seen:\n"
    "                        continue\n"
    "                    seen.add(uid)\n"
    "                    account = by_uid.get(uid)\n"
    "                    if account is None:\n"
    "                        continue\n"
    "                    exp_ts = account.soonest_today_expiring_ts(now=now_ts)\n"
    "                    if exp_ts is None:\n"
    "                        continue\n"
    "                    if not account.ready(model=model, skip_reserve=True):\n"
    "                        continue\n"
    "                    # 到期时刻优先；同一秒按轮播列表先后，而不是 uid。\n"
    "                    today.append((exp_ts, position, account))\n"
    "                if today:\n"
    "                    today.sort(key=lambda item: (item[0], item[1]))\n"
    "                    return today[0][2]\n"
    "            for uid in rotation:\n"
    "                if uid in exclude:\n"
    "                    continue\n"
    "                account = by_uid.get(uid)\n"
    "                if account is not None and account.ready(model=model):\n"
    "                    return account\n"
    "            return None\n"
)


def ensure_wb_accounts_pick_rotation():
    """v2.9.0 起上游把 pick() 拆出 _pick_from() 并加登录预热分流。

    本地在 pick() 里的 Key 轮播顺序块与上游新结构不在同一个冲突块内：冲突
    解决先采用上游的 _pick_from 定义，本函数再把轮播块按锚点重放进上游新
    pick() 的 allowed 过滤之后（先于 page 切片与预热分流，保持本地语义）。
    已重放过则幂等跳过；锚点变化就报错，不能静默丢掉轮播。
    """
    path = "backend/wb_accounts.py"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    start = text.find(WB_ACCOUNTS_PICK_HEADER)
    if start < 0:
        raise SystemExit("wb_accounts.py 找不到 pick()，需人工处理")
    end = text.find("\n    def ", start + len(WB_ACCOUNTS_PICK_HEADER))
    if end < 0:
        end = len(text)
    body = text[start:end]
    if 'getattr(allowed, "rotation_order", None)' in body:
        return []
    if body.count(WB_ACCOUNTS_PICK_ALLOWED_PAGE_ANCHOR) != 1:
        raise SystemExit("wb_accounts.py pick() 的 allowed/page 锚点已变化，需人工处理")
    body = body.replace(
        WB_ACCOUNTS_PICK_ALLOWED_PAGE_ANCHOR,
        "        if allowed is not None:\n"
        "            snapshot = [a for a in snapshot if a.uid in allowed]\n"
        + WB_ACCOUNTS_ROTATION_PICK_BLOCK
        + "        if page is not None:\n",
        1,
    )
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        text[:start] + body + text[end:]
    )
    print("  本地语义保留：Key 轮播顺序（wb_accounts.pick）")
    return [path]


def ensure_checkin_state_today():
    """v2.9.2：两边都把写死的日期改成动态 today；合并后只留本地一处取值。

    上游在测试开头加了 `import wb_time` 与 `today = ...`（非冲突区自动并进来），
    本地在 `account.realm = "intl"` 之后也取了一次 today。两者语义相同，保留
    本地写法，删掉上游开头那两行，避免重复赋值和冗余导入。
    """
    path = "tests/_test_checkin_state.py"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    old = (
        "    def test_prev_checkin_keeps_its_own_updated_iso(self):\n"
        "        import wb_time\n"
        '        today = wb_time.strftime("%Y-%m-%d")\n'
    )
    new = "    def test_prev_checkin_keeps_its_own_updated_iso(self):\n"
    if old in text:
        io.open(path, "w", encoding="utf-8", newline="\n").write(
            text.replace(old, new, 1)
        )
        print("  去掉重复的动态 today 取值：tests/_test_checkin_state.py")
        return [path]
    return []


DASHBOARD_WORKER_LOCAL_CSS = (
    "#chatScheduling .worker-mode-head{margin-top:22px}\n"
    "#chatScheduling .worker-mode-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}\n"
    "#chatScheduling .worker-custom-row{display:flex;flex-wrap:wrap;align-items:center;gap:16px;margin:12px 0}\n"
    "#workerMonitor{overflow-x:auto;margin-top:10px}\n"
    "#workerMonitor .schedule-metrics{margin:10px 0}\n"
    "#workerMonitor table{width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}\n"
)


def ensure_dashboard_worker_styles():
    """v2.9.2：上游把 worker 区改成 settings-* 类，本地旧类规则已无标记使用。"""
    path = "frontend/dashboard.html"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    if "settings-worker-custom" not in text or "settings-worker-monitor" not in text:
        return []
    if DASHBOARD_WORKER_LOCAL_CSS not in text:
        return []
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        text.replace(DASHBOARD_WORKER_LOCAL_CSS, "", 1)
    )
    print("  清理已被上游 settings-* 取代的本地 worker 样式")
    return [path]


def ensure_dashboard_quwork_settings_group():
    """v2.9.6：主题一致性测试要求 data-cat == data-settings-group；QuWork 随 api 组。"""
    path = "frontend/dashboard.html"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    old = (
        '    <section data-cat="network" data-settings-group="api" '
        'data-setting-keywords="quwork qurwork QuWork 网页积分">'
    )
    new = (
        '    <section data-cat="api" data-settings-group="api" '
        'data-setting-keywords="quwork qurwork QuWork 网页积分">'
    )
    if old in text:
        text = text.replace(old, new, 1)
    elif new not in text:
        raise SystemExit("dashboard.html QuWork 设置分组锚点已变化，需人工处理")
    else:
        return []
    io.open(path, "w", encoding="utf-8", newline="\n").write(text)
    print("  设置分组一致：QuWork 区块归入 api 组（dashboard）")
    return [path]


def ensure_deep_engine_fallback_unification():
    """v2.9.4：本地的 routeRequested 与上游的 lookupModel 是同一个「降级后
    重新查询路由用的模型」。冲突块统一用 routeRequested 后，上游自动合入的
    lookupModel 声明与 fallbackActive 赋值就变成死变量，必须删掉，否则 Go
    编译报 declared and not used。"""
    path = "gateway/cmd/wb-gateway/deep_engine.go"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    if "lookupModel" not in text and "fallbackActive" not in text:
        return []
    original = text
    text = re.sub(
        r"\n\t\tlookupModel := requested\n"
        r"\t\tif fallbackActive \{\n"
        r"\t\t\tlookupModel = initialModel\n"
        r"\t\t\}",
        "",
        text,
    )
    text = text.replace("\tfallbackActive := false\n", "")
    if "lookupModel" in text or "fallbackActive" in text:
        raise SystemExit("deep_engine.go 仍残留 lookupModel/fallbackActive，需人工处理")
    if text == original:
        return []
    io.open(path, "w", encoding="utf-8", newline="\n").write(text)
    print("  统一降级后查询模型变量：deep_engine.go（routeRequested）")
    return [path]


def ensure_realm_fallback_routing_and_quwork():
    """v2.9.6：出口优先链路补回本地 QuWork 分支，并传入路由顺序用于遥测。"""
    path = "backend/wb_realm_fallback.py"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    original = text
    old_sig = (
        "def _open_realm_first(payload, session_key, requested, realm, plan, legacy_first,\n"
        "                      allowed_accounts, primary_opener, kwargs):\n"
    )
    new_sig = (
        "def _open_realm_first(payload, session_key, requested, realm, plan, legacy_first,\n"
        "                      allowed_accounts, primary_opener, kwargs,\n"
        "                      routing_order=None):\n"
    )
    if old_sig in text:
        text = text.replace(old_sig, new_sig, 1)
    elif new_sig not in text:
        raise SystemExit("wb_realm_fallback.py 的 _open_realm_first 签名已变化，需人工处理")
    old_call = (
        "        return _open_realm_first(payload, session_key, requested, realm, plan,\n"
        "                                 legacy_first, allowed_accounts, primary_opener, kwargs)\n"
    )
    new_call = (
        "        return _open_realm_first(payload, session_key, requested, realm, plan,\n"
        "                                 legacy_first, allowed_accounts, primary_opener, kwargs,\n"
        "                                 routing_order=routing_order)\n"
    )
    if old_call in text:
        text = text.replace(old_call, new_call, 1)
    elif new_call not in text:
        raise SystemExit("wb_realm_fallback.py 的出口优先调用点已变化，需人工处理")
    old_primary = (
        '                if (target in ("codearts", "raccoon") and index == 0\n'
        "                        and hops == 0 and primary_opener is not None):\n"
    )
    new_primary = (
        '                if (target in ("codearts", "raccoon", "quwork")\n'
        "                        and index == 0 and hops == 0\n"
        "                        and primary_opener is not None):\n"
    )
    if old_primary in text:
        text = text.replace(old_primary, new_primary, 1)
    elif new_primary not in text:
        raise SystemExit("wb_realm_fallback.py 的出口优先主开流分支已变化，需人工处理")
    old_branch = (
        '                elif target == "raccoon":\n'
        "                    stream, account, effort = _open_raccoon(body, session_key, allowed_accounts)\n"
        "                else:\n"
    )
    new_branch = (
        '                elif target == "raccoon":\n'
        "                    stream, account, effort = _open_raccoon(body, session_key, allowed_accounts)\n"
        '                elif target == "quwork":\n'
        "                    stream, account, effort = _open_quwork(body, session_key, allowed_accounts)\n"
        "                else:\n"
    )
    if old_branch in text:
        text = text.replace(old_branch, new_branch, 1)
    elif new_branch not in text:
        raise SystemExit("wb_realm_fallback.py 的出口优先分支已变化，需人工处理")
    old_served = (
        '                served = (target if target in ("codearts", "raccoon")\n'
        '                          else str(getattr(account, "realm", "") or target))\n'
    )
    new_served = (
        '                served = (target if target in ("codearts", "raccoon", "quwork")\n'
        '                          else str(getattr(account, "realm", "") or target))\n'
    )
    if old_served in text:
        text = text.replace(old_served, new_served, 1)
    elif new_served not in text:
        raise SystemExit("wb_realm_fallback.py 的出口优先 served 计算已变化，需人工处理")
    if text != original:
        io.open(path, "w", encoding="utf-8", newline="\n").write(text)
        print("  本地语义保留：QuWork 分支与路由顺序遥测（wb_realm_fallback）")
        return [path]
    return []


def ensure_dispatch_rotation_slow_mode():
    """v2.9.6：Go 轮播路径同时遵守慢速模式的有效并发上限。"""
    path = "gateway/internal/dispatch/dispatch.go"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    old = (
        "\t\t\tif limit > 0 && p.accounts[a.UID] >= limit {\n"
        "\t\t\t\tcontinue\n"
        "\t\t\t}\n"
    )
    new = (
        "\t\t\taccLimit := limit\n"
        "\t\t\tif len(slow) > 0 && slow[0].Active(in.Realm) {\n"
        "\t\t\t\taccLimit = slow[0].EffectiveLimit(limit, a.MaxConcurrent)\n"
        "\t\t\t}\n"
        "\t\t\tif accLimit > 0 && p.accounts[a.UID] >= accLimit {\n"
        "\t\t\t\tcontinue\n"
        "\t\t\t}\n"
    )
    if old in text:
        # 该判断只出现在本地 rotation 分支内。
        if text.count(old) != 1:
            raise SystemExit("dispatch.go 轮播并发判断出现多份，需人工处理")
        text = text.replace(old, new, 1)
    elif new not in text:
        raise SystemExit("dispatch.go 轮播并发判断锚点已变化，需人工处理")
    else:
        return []
    io.open(path, "w", encoding="utf-8", newline="\n").write(text)
    print("  本地语义保留：Go 轮播遵守慢速模式并发上限（dispatch）")
    return [path]


def git(*args, check=True):
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8"
    )
    if check and result.returncode != 0:
        raise SystemExit(
            "git %s 失败：%s" % (" ".join(args), (result.stderr or result.stdout).strip())
        )
    return result.stdout.strip()


def version_tuple(text):
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?$", str(text or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups() if part is not None)


def current_version():
    text = io.open(VERSION_FILE, encoding="utf-8").read()
    match = re.search(r'server_version = "wb-proxy/([^"]+)"', text)
    if not match:
        raise SystemExit("%s 里读不到 server_version" % VERSION_FILE)
    return match.group(1)


def latest_upstream_tag():
    """上游最新的稳定 tag；预发布（2.6.0-preview.8）与日期 tag 一律跳过。"""
    tags = git("tag", "--list", "v*", "--merged", "upstream/main").split("\n")
    best = None
    for tag in tags:
        tag = tag.strip()
        if not STABLE_TAG_RE.match(tag):
            continue
        parsed = version_tuple(tag)
        if best is None or parsed > best[0]:
            best = (parsed, tag)
    return best[1] if best else ""


def replace_exact(text, old, new):
    """只在 old 后面不是数字或点时替换。

    没有这个边界，`PKG_VERSION:=2.6.1` 会命中 `PKG_VERSION:=2.6.1.0` 的前缀，
    再追加一次就变成 2.6.1.0.0——这个坑踩过一次。
    """
    return re.sub(re.escape(old) + r"(?![\d.])", lambda _match: new, text)


def check_conflict_paths(paths):
    """规则表以外的冲突路径一律报错。"""
    unknown = [path for path in paths if path.strip() and path.strip() not in CONFLICT_RULES]
    if unknown:
        raise SystemExit(
            "有规则表以外的冲突文件，需人工处理：" + "、".join(unknown)
        )


def ensure_no_unmerged_paths(paths):
    """合并结束后仍有未合并路径，说明规则表没处理干净。"""
    remaining = [path for path in paths if path.strip()]
    if remaining:
        raise SystemExit(
            "合并后仍有未合并路径，需人工处理：" + "、".join(remaining)
        )


def resolve_conflict_text(path, text, version):
    """把一份带冲突标记的文件文本按规则解成合并结果。

    README/README_EN 取上游冲突块后重放本地定制；CHANGELOG 两边条目都留。
    """
    applied = [
        (old.format(ver=version), new.format(ver=version))
        for old, new in CONFLICT_RULES.get(path, [])
    ]
    keep_both = path in KEEP_BOTH_FILES

    def repl(match):
        ours = match.group(1)
        theirs = match.group(2)
        merger = CONFLICT_MERGERS.get(path)
        if merger is not None:
            return merger(ours, theirs)
        if keep_both:
            # 上游新段仍写成三段版本号，发布门禁按四段 vX.Y.Z.0 取说明；
            # 冲突块里只改最上面的新段标题，不能动历史段的标题。
            theirs = re.sub(
                r"^## v%s\s*$" % re.escape(version),
                "## v%s.0" % version,
                theirs,
                count=1,
                flags=re.M,
            )
            # 双方都在冲突块末尾带上了同一旧版的标题：本地是四段版本，上游是
            # 原三段版本。两者下面的公共正文只有一个，合并时只留本地的四段标题。
            lines = theirs.rstrip("\n").split("\n")
            if lines and re.match(r"^## v\d+\.\d+\.\d+$", lines[-1]):
                base_version = lines[-1][len("## v"):]
                # 本地发布版标题可能是 vX.Y.Z.0，也可能带说明后缀，都算同一
                # 上游版本的四段式本地后继，避免留下上游的重复旧段标题。
                if re.search(r"^## v%s\.\d+(?:\s|$)" % re.escape(base_version), ours, re.M):
                    lines.pop()
                    while lines and not lines[-1].strip():
                        lines.pop()
            theirs = "\n".join(lines)
            return theirs.rstrip("\n") + "\n\n" + ours.lstrip("\n").rstrip("\n") + "\n"
        for old, new in applied:
            theirs = replace_exact(theirs, old, new)
        return theirs

    out = BLOCK_RE.sub(repl, text)
    if re.search(r"^(?:<<<<<<<|=======|>>>>>>>)", out, re.M):
        raise SystemExit("%s 解决后仍有冲突标记" % path)
    return out


def resolve_conflicts(version):
    """按规则表解决冲突；出现规则表以外的文件直接失败。"""
    check_conflict_paths(git("diff", "--name-only", "--diff-filter=U").split("\n"))

    resolved = 0
    touched = []
    for path in CONFLICT_RULES:
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        if "<<<<<<<" not in text:
            continue
        out = resolve_conflict_text(path, text, version)
        io.open(path, "w", encoding="utf-8", newline="\n").write(out)
        resolved += 1
        touched.append(path)
        print("  冲突已解决：%s" % path)
    return resolved, touched


def cmd_check():
    upstream_tag = latest_upstream_tag()
    if not upstream_tag:
        raise SystemExit("上游没有可用的稳定 tag")
    upstream_version = upstream_tag.lstrip("v")
    ours = current_version()
    newer = version_tuple(upstream_version) > version_tuple(ours)
    print("上游最新稳定版：%s；本仓库：%s；上游更新：%s" % (upstream_version, ours, newer))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with io.open(out, "a", encoding="utf-8") as handle:
            handle.write("newer=%s\n" % ("true" if newer else "false"))
            handle.write("upstream_version=%s\n" % upstream_version)
            handle.write("upstream_tag=%s\n" % upstream_tag)
    return 0


# 上游每次发版都会在文档与部署文件里写回自己的地址，这些位置跟版本号无关、
# 不产生冲突，所以 resolve_conflicts 碰不到。只归一这些文件，不碰 tests/ 与
# 代码：那里的上游地址有些是测试夹具，改了会把断言改坏。
DOC_TARGETS = [
    "README.md",
    "README_EN.md",
    "docs/NAS-DOCKER.md",
    "docs/SUBBRIDGE.md",
    "docker-compose.yml",
    "quick-deploy.sh",
    "frontend/dashboard.html",
    "wrt/openwrt/workbuddy2api/Makefile",
]


def normalize_refs():
    """把文档与部署文件里残留的上游 owner 地址改回 thntime。"""
    changed = []
    for path in DOC_TARGETS:
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        original = text
        text = text.replace(
            "niyouqianma/workbuddy2api-hub", "thntime/workbuddy2api-hub"
        )
        text = text.replace(
            "PKG_MAINTAINER:=niyouqianma", "PKG_MAINTAINER:=thntime"
        )
        if text != original:
            io.open(path, "w", encoding="utf-8", newline="\n").write(text)
            changed.append(path)
            print("  地址归一：%s" % path)
    return changed


def _replace_group(text, pattern, replacement):
    def repl(match):
        if match.lastindex and match.lastindex >= 3:
            return match.group(1) + replacement + match.group(3)
        return match.group(1) + replacement

    return pattern.sub(repl, text)


def ensure_four_part(version):
    """兜底：把发布可见的版本号统一成上游 X.Y.Z 加第四段 0。

    上游改版本号时通常会被 resolve_conflicts 处理；这里按锚点再扫一遍，防
    「上游没动某个文档、但那个文档还停在旧版本」的漏网。
    """
    expected = version + ".0"
    targets = {
        VERSION_FILE: [
            (re.compile(r'("version"\s*:\s*")([^"]+)(")'), expected),
            (re.compile(r'(server_version\s*=\s*"wb-proxy/)([^"]+)(")'), expected),
        ],
        "wrt/openwrt/workbuddy2api/Makefile": [
            (re.compile(r"(PKG_VERSION:=)([\d.]+)"), expected),
        ],
        "README.md": [
            (re.compile(r"(Release-v)([\d.]+)(-2496ED)"), expected),
            (re.compile(r'(alt="Version )([\d.]+)(")'), expected),
        ],
        "README_EN.md": [
            (re.compile(r"(Release-v)([\d.]+)(-2496ED)"), expected),
            (re.compile(r'(alt="Version )([\d.]+)(")'), expected),
        ],
        "docs/NAS-DOCKER.md": [
            (re.compile(r"(:v)([\d.]+)(`)"), expected),
        ],
    }
    touched = []
    for path, rules in targets.items():
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        original = text
        for pattern, replacement in rules:
            text = _replace_group(text, pattern, replacement)
        if path in ("README.md", "README_EN.md"):
            text = text.replace("blob/v%s/" % version, "blob/v%s/" % expected)
            text = text.replace("releases/download/v%s/" % version,
                                "releases/download/v%s/" % expected)
            text = text.replace("-v%s.zip" % version, "-v%s.zip" % expected)
        if text != original:
            io.open(path, "w", encoding="utf-8", newline="\n").write(text)
            touched.append(path)
            print("  版本号兜底改写：%s" % path)
    changelog = "docs/CHANGELOG.md"
    try:
        text = io.open(changelog, encoding="utf-8").read()
    except FileNotFoundError:
        text = None
    if text is not None:
        new_text = re.sub(
            r"^## v%s\s*$" % re.escape(version),
            "## v%s" % expected,
            text,
            count=1,
            flags=re.M,
        )
        if new_text != text:
            io.open(changelog, "w", encoding="utf-8", newline="\n").write(new_text)
            touched.append(changelog)
            print("  版本号兜底改写：%s" % changelog)
    return touched


# 本地 README 定制：上游每次改文档都可能把它们冲掉，合并后按锚点重新放回去。
README_LOCAL_MARKERS = {
    "README.md": [
        "本仓库是私有仓库",
        "本仓库为私有自用分支",
        "git clone https://github.com/thntime/workbuddy2api-hub.git",
    ],
    "README_EN.md": [
        "This repository is private",
        "This is a private personal fork",
        "git clone https://github.com/thntime/workbuddy2api-hub.git",
    ],
}

README_SPONSOR_RE = {
    "README.md": re.compile(
        r"> 想出现在这里？联系 \[ardeyouxipianyi@gmail\.com\]\(mailto:ardeyouxipianyi@gmail\.com\)"
    ),
    "README_EN.md": re.compile(
        r"> Want to be listed here\? Contact \[ardeyouxipianyi@gmail\.com\]\(mailto:ardeyouxipianyi@gmail\.com\)"
    ),
}
README_SPONSOR_NOTE = {
    "README.md": "> 本仓库为私有自用分支，赞助商列表沿用上游记录，仅供参考。",
    "README_EN.md": "> This is a private personal fork; the sponsor list is kept from upstream for reference.",
}
# 上游 v2.7.8 起把「方式一 / Option 1」改成了普通小标题；新旧两种标题都认，
# 仍按「标题 + bash 代码块」整段替换成本仓库的 clone 部署方式。
README_QUICK_RE = {
    "README.md": re.compile(
        r"\*\*(?:方式一：)?[^\n]*一键脚本[^\n]*\*\*[^\n]*\n\n```bash\n.*?\n```\n", re.S
    ),
    "README_EN.md": re.compile(
        r"\*\*(?:Option 1: )?[^\n]*[Oo]ne-[Ll]ine [Ss]cript[^\n]*\*\*[^\n]*\n\n```bash\n.*?\n```\n",
        re.S,
    ),
}
README_QUICK_BLOCK = {
    "README.md": (
        "**一键脚本**：\n\n"
        "> 本仓库是私有仓库，`raw.githubusercontent.com` 的匿名地址读不到内容，请先 clone 再本地执行。\n\n"
        "```bash\n"
        "git clone https://github.com/thntime/workbuddy2api-hub.git\n"
        "bash workbuddy2api-hub/quick-deploy.sh\n"
        "```\n"
    ),
    "README_EN.md": (
        "**One-line script**:\n\n"
        "> This repository is private, so anonymous `raw.githubusercontent.com` URLs return nothing. Clone it first and run the script locally.\n\n"
        "```bash\n"
        "git clone https://github.com/thntime/workbuddy2api-hub.git\n"
        "bash workbuddy2api-hub/quick-deploy.sh\n"
        "```\n"
    ),
}
README_STAR_RE = {
    "README.md": re.compile(
        r"\n+(?:## ⭐ Star 趋势.*|<p align=\"center\">\s*"
        r"<a href=\"https://star-history\.com/[^\n]*\n.*?</p>\s*)\Z",
        re.S,
    ),
    "README_EN.md": re.compile(
        r"\n+(?:## Star History.*|<p align=\"center\">\s*"
        r"<a href=\"https://star-history\.com/[^\n]*\n.*?</p>\s*)\Z",
        re.S,
    ),
}
# 本地还固定声明「私有自用分支」。上游 v2.7.8 重写 README 后旧位置消失，改按
# 新版「双内核与回退」标题重新插入；标题改名就报错，不静默丢掉这条本地声明。
README_PRIVATE_MARKER = {
    "README.md": "本仓库为私有自用分支",
    "README_EN.md": "This is a private personal fork",
}
README_PRIVATE_NOTE = {
    "README.md": "> 本仓库为私有自用分支，仅供个人使用。",
    "README_EN.md": "> This is a private personal fork; for personal use only.",
}
README_PRIVATE_ANCHOR_RE = {
    "README.md": re.compile(r"^## [^\n]*双内核[^\n]*$", re.M),
    "README_EN.md": re.compile(r"^## [^\n]*Dual Engines & Rollback[^\n]*$", re.M),
}


def apply_readme_overlay(text, path):
    """把本地 README 定制重新放回去；锚点找不到就报错，不静默丢。"""
    if path not in README_LOCAL_MARKERS:
        return text

    sponsor_note = README_SPONSOR_NOTE[path]
    if sponsor_note not in text:
        new_text, count = README_SPONSOR_RE[path].subn(
            lambda _match: sponsor_note, text, count=1
        )
        # 上游自 v2.7.4 起删掉了赞助商段落：没有可替换的锚点时无需重放这条本地
        # 说明，不能因此卡死整次同步。其它本地定制仍由下面的标记检查兜底。
        if count:
            text = new_text

    markers = README_LOCAL_MARKERS[path]
    if not all(marker in text for marker in markers):
        new_text, count = README_QUICK_RE[path].subn(
            lambda _match: README_QUICK_BLOCK[path], text, count=1
        )
        if count == 0:
            raise SystemExit("%s 找不到一键脚本的上游锚点" % path)
        text = new_text

    if "star-history.com" in text:
        new_text, count = README_STAR_RE[path].subn("", text, count=1)
        if count == 0:
            raise SystemExit("%s 找不到 Star History 段" % path)
        text = new_text

    if README_PRIVATE_MARKER[path] not in text:
        new_text, count = README_PRIVATE_ANCHOR_RE[path].subn(
            lambda match: match.group(0) + "\n\n" + README_PRIVATE_NOTE[path],
            text,
            count=1,
        )
        if count == 0:
            raise SystemExit("%s 找不到私有自用说明的上游锚点" % path)
        text = new_text

    missing = [marker for marker in README_LOCAL_MARKERS[path] if marker not in text]
    if missing:
        raise SystemExit("%s 本地定制丢失：%s" % (path, "、".join(missing)))
    return text


def apply_local_overlays():
    """对 README/README_EN 无条件重放本地定制（不只冲突时才做）。"""
    changed = []
    for path in README_LOCAL_MARKERS:
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        original = text
        text = apply_readme_overlay(text, path)
        if text != original:
            io.open(path, "w", encoding="utf-8", newline="\n").write(text)
            changed.append(path)
            print("  本地定制重放：%s" % path)
    return changed


def changelog_headings(text):
    return re.findall(r"^## (v[^\n]+)$", text, re.M)


def ensure_local_changelog_entries(local_headings, upstream_tag):
    """合并后本地独有的 CHANGELOG 条目必须还在。"""
    if not os.path.exists("docs/CHANGELOG.md"):
        return
    upstream_text = git("show", "%s:docs/CHANGELOG.md" % upstream_tag, check=False)
    upstream_headings = set(changelog_headings(upstream_text))
    local_only = [heading for heading in local_headings
                  if heading not in upstream_headings]
    current = io.open("docs/CHANGELOG.md", encoding="utf-8").read()
    missing = [heading for heading in local_only if ("## " + heading) not in current]
    if missing:
        raise SystemExit(
            "本地 CHANGELOG 条目丢失，需人工处理：" + "、".join(missing)
        )


README_SUITE_COUNT_RE = {
    "README.md": re.compile(r"\d+ 个套件：\d+ 个 Python \+ \d+ 个 JS"),
    "README_EN.md": re.compile(r"\*\*\d+ test suites\*\*: \d+ Python \+ \d+ JS"),
}


def sync_readme_suite_count():
    """按 tests/ 里的实际文件数刷新 README 中英文的套件计数。

    上游只统计它自己的套件数，本仓库有额外的本地测试；照抄上游会让发布工程
    测试报红。每次合并后重算，找不到计数文案就报错，避免悄悄漏改。
    """
    if not os.path.isdir("tests"):
        return []
    names = [name for name in os.listdir("tests")
             if name.startswith("_test_") and name.endswith((".py", ".js"))]
    py = sum(1 for name in names if name.endswith(".py"))
    js = len(names) - py
    replacements = {
        "README.md": "%d 个套件：%d 个 Python + %d 个 JS" % (len(names), py, js),
        "README_EN.md": "**%d test suites**: %d Python + %d JS" % (len(names), py, js),
    }
    changed = []
    for path, pattern in README_SUITE_COUNT_RE.items():
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        new_text, count = pattern.subn(replacements[path], text, count=1)
        if count == 0:
            raise SystemExit("%s 找不到套件计数锚点" % path)
        if new_text != text:
            io.open(path, "w", encoding="utf-8", newline="\n").write(new_text)
            changed.append(path)
            print("  套件计数同步：%s" % path)
    return changed


def cmd_merge():
    upstream_tag = latest_upstream_tag()
    upstream_version = upstream_tag.lstrip("v")
    print("合并 %s（%s）" % (upstream_tag, upstream_version))

    missing_rules = [path for path in CONFLICT_RULES if not os.path.exists(path)]
    if missing_rules:
        raise SystemExit(
            "规则表里的文件不存在，需人工处理：" + "、".join(missing_rules)
        )

    local_headings = []
    if os.path.exists("docs/CHANGELOG.md"):
        local_headings = changelog_headings(
            io.open("docs/CHANGELOG.md", encoding="utf-8").read()
        )

    merge = subprocess.run(
        ["git", "merge", upstream_tag, "--no-edit"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if merge.returncode == 0:
        print("  快进/无冲突合并完成")
        touched = []
    else:
        unmerged = git("diff", "--name-only", "--diff-filter=U", check=False).split("\n")
        if not [path for path in unmerged if path.strip()]:
            raise SystemExit(
                "git merge 失败：%s" % (merge.stderr or merge.stdout).strip()
            )
        print("  出现冲突，按规则表解决")
        _resolved, touched = resolve_conflicts(upstream_version)

    # 冲突解决完，再把已知位置的四段版本号按锚点扫一遍：上游可能改了其中某个
    # 文件但没造成冲突（比如只动了同文件别处），那也要跟上。
    touched += ensure_four_part(upstream_version)
    touched += normalize_refs()
    touched += apply_local_overlays()
    touched += sync_readme_suite_count()
    touched += ensure_provider_first_measurement()
    touched += ensure_wb_accounts_pick_rotation()
    touched += ensure_checkin_state_today()
    touched += ensure_dashboard_worker_styles()
    touched += ensure_dashboard_quwork_settings_group()
    touched += ensure_deep_engine_fallback_unification()
    touched += ensure_realm_fallback_routing_and_quwork()
    touched += ensure_dispatch_rotation_slow_mode()
    ensure_local_changelog_entries(local_headings, upstream_tag)
    expected = upstream_version + ".0"

    # 只暂存规则表里的文件，别把工作区其他东西卷进这次自动提交。
    # 解冲突时写回文件还不够：必须先 git add，未合并索引才会清掉；这一步
    # 放在检查「是否还有未合并路径」之前，否则每次有冲突都会被自己拦住。
    staged = sorted({path for path in touched if os.path.exists(path)})
    if staged:
        git("add", "--", *staged)
    ensure_no_unmerged_paths(git("diff", "--name-only", "--diff-filter=U").split("\n"))
    merge_head = git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    has_staged = bool(git("diff", "--cached", "--name-only", check=False).strip())
    if merge_head or has_staged:
        git(
            "commit", "-q",
            "-m", "chore(sync): 自动合并上游 v%s 并同步版本号 %s"
            % (upstream_version, expected),
            "-m", "合并上游 v%s，保留本仓库四段版本号、thntime 地址与本地功能定制；"
            "版本号统一为 %s。\n\nMerge upstream v%s while keeping the local "
            "four-part version, thntime addresses and custom features; unify "
            "the release version to %s."
            % (upstream_version, expected, upstream_version, expected),
        )
    ensure_no_unmerged_paths(git("diff", "--name-only", "--diff-filter=U").split("\n"))
    print("  版本号应为 %s，由 tests/_test_release_engineering.py 校验" % expected)
    return 0


def main():
    action = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
    if action == "check":
        return cmd_check()
    if action == "merge":
        return cmd_merge()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
