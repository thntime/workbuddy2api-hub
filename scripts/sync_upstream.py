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
    if ("k.RotationAccounts = slices.Clone(k.RotationAccounts)" in ours
            and "session key" in theirs):
        return "\tk.RotationAccounts = slices.Clone(k.RotationAccounts)\n" + theirs
    raise SystemExit("dispatch.go 冲突形状已变化，需人工处理")


def _merge_dashboard_conflict(ours, theirs):
    """dashboard.html：上游 rc-v2 总览卡片 + 本地 QuWork 卡片与刷新联动。"""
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
    raise SystemExit("dashboard.html 冲突形状已变化，需人工处理")


CONFLICT_MERGERS = {
    "gateway/cmd/wb-gateway/deep_engine.go": _merge_deep_engine_conflict,
    "tests/_test_expiring_priority.py": _merge_expiring_priority_conflict,
    "backend/wb_accounts.py": _merge_wb_accounts_conflict,
    "backend/wb_codearts.py": _merge_wb_codearts_conflict,
    "frontend/dashboard.html": _merge_dashboard_conflict,
    "gateway/cmd/wb-gateway/catalog_metadata.go": _merge_catalog_metadata_conflict,
    "gateway/internal/dispatch/dispatch.go": _merge_dispatch_conflict,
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


def ensure_provider_first_measurement():
    """合并后保留本地 Provider 首字计时；已修过则幂等跳过。"""
    path = "gateway/cmd/wb-gateway/deep_engine.go"
    try:
        text = io.open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return []
    if PROVIDER_FIRST_ELSE_NEW in text:
        return []
    if "written.onContent = func()" not in text:
        # 本地 deepWriter.onContent 已不存在时无需重放，不阻塞上游后续重构。
        return []
    if PROVIDER_FIRST_ELSE_OLD not in text:
        raise SystemExit(
            "deep_engine.go 的 Provider 首字计时语义块已变化，需人工处理"
        )
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        text.replace(PROVIDER_FIRST_ELSE_OLD, PROVIDER_FIRST_ELSE_NEW, 1)
    )
    print("  本地语义保留：Provider 首字统计")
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
