#!/usr/bin/env python3
"""把上游新稳定版本合并进本仓库的辅助脚本（供 sync-upstream.yml 调用）。

只做四件事，测试与推送交给 workflow：
1. 找出上游最新的稳定 tag（vX.Y.Z，草稿与预发布一律跳过）；
2. 与本仓库 wb_proxy.py 里的 server_version 比较，判断是否真有新版；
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

# 冲突文件 -> 在该文件的冲突块里，需要把上游的 X.Y.Z 改写成的样子。
# 键是文件路径，值是按 {ver}（三段版本号）格式化的 (old, new) 规则。
CONFLICT_RULES = {
    "README.md": [
        ("https://github.com/niyouqianma/workbuddy2api-hub",
         "https://github.com/thntime/workbuddy2api-hub"),
        ("Release-v{ver}-2496ED", "Release-v{ver}.0-2496ED"),
        ('alt="Version {ver}"', 'alt="Version {ver}.0"'),
    ],
    "README_EN.md": [
        ("https://github.com/niyouqianma/workbuddy2api-hub",
         "https://github.com/thntime/workbuddy2api-hub"),
        ("Release-v{ver}-2496ED", "Release-v{ver}.0-2496ED"),
        ('alt="Version {ver}"', 'alt="Version {ver}.0"'),
    ],
    "docs/NAS-DOCKER.md": [
        ("ghcr.io/niyouqianma/workbuddy2api-hub",
         "ghcr.io/thntime/workbuddy2api-hub"),
        (":v{ver}`", ":v{ver}.0`"),
    ],
    "wrt/openwrt/workbuddy2api/Makefile": [
        ("PKG_VERSION:={ver}", "PKG_VERSION:={ver}.0"),
    ],
    "wb_proxy.py": [
        ('"version": "{ver}",', '"version": "{ver}.0",'),
        ('server_version = "wb-proxy/{ver}"', 'server_version = "wb-proxy/{ver}.0"'),
    ],
}

BLOCK_RE = re.compile(
    r"<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n",
    re.S,
)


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
    text = io.open("wb_proxy.py", encoding="utf-8").read()
    match = re.search(r'server_version = "wb-proxy/([^"]+)"', text)
    if not match:
        raise SystemExit("wb_proxy.py 里读不到 server_version")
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


def resolve_conflicts(version):
    """按规则表解决冲突；出现规则表以外的文件直接失败。"""
    unknown = [
        path
        for path in git("diff", "--name-only", "--diff-filter=U").split("\n")
        if path.strip() and path.strip() not in CONFLICT_RULES
    ]
    if unknown:
        raise SystemExit(
            "有规则表以外的冲突文件，需人工处理：" + "、".join(unknown)
        )

    resolved = 0
    touched = []
    for path, rules in CONFLICT_RULES.items():
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        if "<<<<<<<" not in text:
            continue

        applied = [
            (old.format(ver=version), new.format(ver=version)) for old, new in rules
        ]

        def repl(match):
            theirs = match.group(2)
            for old, new in applied:
                theirs = replace_exact(theirs, old, new)
            return theirs

        out = BLOCK_RE.sub(repl, text)
        if re.search(r"^(?:<<<<<<<|=======|>>>>>>>)", out, re.M):
            raise SystemExit("%s 解决后仍有冲突标记" % path)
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
    "dashboard.html",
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


def ensure_four_part(version):
    """兜底：把仍停留在三段形式的版本号改成四段。

    上游改版本号时必然与本仓库冲突、已被 resolve_conflicts 处理过；这里只是防
    「上游没动版本号、但别处把三段写回来了」的漏网，改动前先确认三段确实存在。
    """
    expected = version + ".0"
    targets = {
        "wb_proxy.py": [
            ('"version": "%s",' % version, '"version": "%s",' % expected),
            ('server_version = "wb-proxy/%s"' % version,
             'server_version = "wb-proxy/%s"' % expected),
        ],
        "wrt/openwrt/workbuddy2api/Makefile": [
            ("PKG_VERSION:=%s" % version, "PKG_VERSION:=%s" % expected),
        ],
        "README.md": [
            ("Release-v%s-2496ED" % version, "Release-v%s-2496ED" % expected),
            ('alt="Version %s"' % version, 'alt="Version %s"' % expected),
        ],
        "README_EN.md": [
            ("Release-v%s-2496ED" % version, "Release-v%s-2496ED" % expected),
            ('alt="Version %s"' % version, 'alt="Version %s"' % expected),
        ],
        "docs/NAS-DOCKER.md": [
            (":v%s`" % version, ":v%s`" % expected),
        ],
    }
    touched = []
    for path, rules in targets.items():
        try:
            text = io.open(path, encoding="utf-8").read()
        except FileNotFoundError:
            continue
        original = text
        for old, new in rules:
            text = replace_exact(text, old, new)
        if text != original:
            io.open(path, "w", encoding="utf-8", newline="\n").write(text)
            touched.append(path)
            print("  版本号兜底改写：%s" % path)
    return touched


def cmd_merge():
    upstream_tag = latest_upstream_tag()
    upstream_version = upstream_tag.lstrip("v")
    print("合并 %s（%s）" % (upstream_tag, upstream_version))

    merge = subprocess.run(
        ["git", "merge", upstream_tag, "--no-edit"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if merge.returncode == 0:
        print("  快进/无冲突合并完成")
        touched = []
    else:
        print("  出现冲突，按规则表解决")
        _resolved, touched = resolve_conflicts(upstream_version)

    # 冲突解决完，再把五个已知位置的四段版本号写死一遍：上游可能改了其中某个
    # 文件但没造成冲突（比如只动了同文件别处），那也要跟上。
    touched += ensure_four_part(upstream_version)
    touched += normalize_refs()
    expected = upstream_version + ".0"

    # 只暂存规则表里的文件，别把工作区其他东西卷进这次自动提交。
    staged = sorted({path for path in touched if os.path.exists(path)})
    if staged:
        git("add", "--", *staged)
    git("commit", "-q", "-m",
        "chore(sync): 自动合并上游 v%s 并同步版本号 %s" % (upstream_version, expected),
        check=False)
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
