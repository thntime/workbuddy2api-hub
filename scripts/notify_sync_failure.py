#!/usr/bin/env python3
"""sync-upstream 失败通知：先写运行摘要，Issues 可用时再开 issue。

Issues 在 thntime/workbuddy2api-hub 是关闭的（API 会返回 410）。通知步骤自己
不能失败，否则会把原始合并/测试失败盖住；所有 API 错误都降级为一条提示。
"""

import io
import json
import os
import sys
import urllib.request


def build_summary(version, run_url):
    version = version or "未知版本"
    run_url = run_url or "（缺少运行链接）"
    return "\n".join([
        "## 上游 v%s 自动同步失败" % version,
        "",
        "上游发布了 v%s，自动合并或全量测试未通过，main 没有推送。" % version,
        "",
        "运行日志：%s" % run_url,
        "",
        "常见原因有两种：",
        "1. 出现规则表以外的冲突文件——需要在 scripts/sync_upstream.py 的 CONFLICT_RULES 里补一条规则；",
        "2. 全量测试失败——按日志修代码，修完等下一次定时运行，或手动触发本工作流。",
        "",
        "本地复核：git fetch upstream --tags && python scripts/sync_upstream.py check",
    ])


def write_summary(text, path=None):
    path = path or os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return False
    with io.open(path, "a", encoding="utf-8") as handle:
        handle.write(text + "\n")
    return True


def api_request(method, url, token, payload=None):
    headers = {
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "workbuddy2api-sync",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=15) as response:
        raw = response.read()
    return json.loads(raw.decode("utf-8")) if raw else {}


def notify(version, run_url, env=None, api=api_request):
    env = env or os.environ
    text = build_summary(version, run_url)
    write_summary(text, env.get("GITHUB_STEP_SUMMARY"))
    print(text)

    token = env.get("GITHUB_TOKEN")
    repository = env.get("GITHUB_REPOSITORY")
    if not token or not repository:
        print("未设置 GITHUB_TOKEN/GITHUB_REPOSITORY，跳过开 issue；摘要已写入")
        return 0

    api_base = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    try:
        info = api("GET", "%s/repos/%s" % (api_base, repository), token)
        if not info.get("has_issues"):
            print("Issues 已关闭，跳过开 issue；失败详情已写入运行摘要")
            return 0
        title = "上游 v%s 自动同步失败" % version
        issues = api(
            "GET",
            "%s/repos/%s/issues?state=open&per_page=100" % (api_base, repository),
            token,
        )
        hit = next((item for item in issues if item.get("title") == title), None)
        if hit:
            api(
                "POST",
                "%s/repos/%s/issues/%s/comments" % (api_base, repository, hit["number"]),
                token,
                {"body": text},
            )
            print("已在 issue #%s 追加评论" % hit["number"])
        else:
            api(
                "POST",
                "%s/repos/%s/issues" % (api_base, repository),
                token,
                {"title": title, "body": text},
            )
            print("已开 issue")
    except Exception as exc:
        print("写 issue 失败（运行摘要已保留）：%s" % exc)
    return 0


def main():
    version = os.environ.get("UPSTREAM_VERSION", "").strip()
    run_url = os.environ.get("RUN_URL", "").strip()
    if not version or not run_url:
        print("缺少 UPSTREAM_VERSION 或 RUN_URL，仍写摘要")
    return notify(version, run_url)


if __name__ == "__main__":
    sys.exit(main())
