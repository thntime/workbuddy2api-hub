# -*- coding: utf-8 -*-
"""同步上游脚本与失败通知的回归测试。

Run with: python tests/_test_sync_upstream.py
"""
import io
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import notify_sync_failure
import sync_upstream as S


class ConflictResolutionTests(unittest.TestCase):
    def test_readme_conflict_rewrites_owner_and_version(self):
        text = (
            "<<<<<<< HEAD\n"
            '  <a href="https://github.com/thntime/workbuddy2api-hub/releases">'
            '<img src="https://img.shields.io/badge/Release-v2.6.1.1-2496ED?style=flat-square" '
            'alt="Version 2.6.1.1"></a>\n'
            "=======\n"
            '  <a href="https://github.com/niyouqianma/workbuddy2api-hub/releases">'
            '<img src="https://img.shields.io/badge/Release-v2.7.1-2496ED?style=flat-square" '
            'alt="Version 2.7.1"></a>\n'
            ">>>>>>> v2.7.1\n"
        )
        out = S.resolve_conflict_text("README.md", text, "2.7.1")
        self.assertIn("https://github.com/thntime/workbuddy2api-hub/releases", out)
        self.assertIn("Release-v2.7.1.0-2496ED", out)
        self.assertIn('alt="Version 2.7.1.0"', out)
        self.assertNotIn("<<<<<<<", out)

    def test_changelog_conflict_keeps_both_sides(self):
        text = (
            "<<<<<<< HEAD\n"
            "## v2.6.1.1\n\n"
            "- local fix\n"
            "=======\n"
            "## v2.7.1\n\n"
            "- upstream release\n"
            ">>>>>>> v2.7.1\n"
        )
        out = S.resolve_conflict_text("docs/CHANGELOG.md", text, "2.7.1")
        self.assertIn("## v2.6.1.1", out)
        self.assertIn("## v2.7.1", out)
        self.assertLess(out.index("## v2.7.1"), out.index("## v2.6.1.1"))
        self.assertIn("- local fix", out)
        self.assertIn("- upstream release", out)

    def test_unknown_conflict_and_unmerged_paths_fail(self):
        with self.assertRaises(SystemExit) as caught:
            S.check_conflict_paths(["docker-compose.yml", "unknown.txt"])
        self.assertIn("unknown.txt", str(caught.exception))
        with self.assertRaises(SystemExit) as caught:
            S.ensure_no_unmerged_paths(["docs/CHANGELOG.md"])
        self.assertIn("docs/CHANGELOG.md", str(caught.exception))

    def test_version_anchors_replace_badge_and_nas_tag(self):
        badge = re.compile(r"(Release-v)([\d.]+)(-2496ED)")
        self.assertEqual(
            S._replace_group("Release-v2.7.1-2496ED", badge, "2.7.1.0"),
            "Release-v2.7.1.0-2496ED",
        )
        nas = re.compile(r"(:v)([\d.]+)(`)")
        self.assertEqual(
            S._replace_group(":v2.6.1.1`", nas, "2.7.1.0"),
            ":v2.7.1.0`",
        )
        pkg = re.compile(r"(PKG_VERSION:=)([\d.]+)")
        self.assertEqual(
            S._replace_group("PKG_VERSION:=2.6.1.1", pkg, "2.7.1.0"),
            "PKG_VERSION:=2.7.1.0",
        )


class ReadmeOverlayTests(unittest.TestCase):
    def test_readme_overlay_restores_local_customizations(self):
        upstream = (
            "> 想出现在这里？联系 [ardeyouxipianyi@gmail.com](mailto:ardeyouxipianyi@gmail.com)\n\n"
            "**方式一：稳定版一键脚本**\n\n"
            "```bash\n"
            "curl -fsSL https://raw.githubusercontent.com/niyouqianma/workbuddy2api-hub/main/quick-deploy.sh | bash\n"
            "```\n\n"
            "## ⭐ Star 趋势\n\n"
            '<img src="https://api.star-history.com/svg?repos=niyouqianma/workbuddy2api-hub">\n'
        )
        out = S.apply_readme_overlay(upstream, "README.md")
        self.assertIn("本仓库为私有自用分支", out)
        self.assertIn("本仓库是私有仓库", out)
        self.assertIn("git clone https://github.com/thntime/workbuddy2api-hub.git", out)
        self.assertNotIn("star-history.com", out)
        self.assertEqual(out, S.apply_readme_overlay(out, "README.md"))

    def test_readme_en_overlay_restores_local_customizations(self):
        upstream = (
            "> Want to be listed here? Contact [ardeyouxipianyi@gmail.com](mailto:ardeyouxipianyi@gmail.com)\n\n"
            "**Option 1: One-Line Script (Recommended)**\n\n"
            "```bash\n"
            "curl -fsSL https://raw.githubusercontent.com/niyouqianma/workbuddy2api-hub/main/quick-deploy.sh | bash\n"
            "```\n\n"
            "## Star History\n\n"
            '<img src="https://api.star-history.com/svg?repos=niyouqianma/workbuddy2api-hub">\n'
        )
        out = S.apply_readme_overlay(upstream, "README_EN.md")
        self.assertIn("This is a private personal fork", out)
        self.assertIn("This repository is private", out)
        self.assertIn("git clone https://github.com/thntime/workbuddy2api-hub.git", out)
        self.assertNotIn("star-history.com", out)

    def test_readme_overlay_tolerates_missing_sponsor_section(self):
        # 上游 v2.7.4 起删掉了赞助商段落；此时本地说明无需重放，也不能报错。
        text = (
            "> 本仓库为私有自用分支，仅供个人使用。\n\n"
            "> 本仓库是私有仓库，`raw.githubusercontent.com` 的匿名地址读不到内容，请先 clone 再本地执行。\n\n"
            "```bash\n"
            "git clone https://github.com/thntime/workbuddy2api-hub.git\n"
            "```\n"
        )
        self.assertEqual(S.apply_readme_overlay(text, "README.md"), text)

    def test_overlay_fails_when_anchor_missing(self):
        with self.assertRaises(SystemExit) as caught:
            S.apply_readme_overlay("nothing local here", "README.md")
        self.assertIn("README.md", str(caught.exception))


class NotifyTests(unittest.TestCase):
    def test_issues_disabled_writes_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = os.path.join(tmp, "summary.md")
            env = {
                "GITHUB_STEP_SUMMARY": summary,
                "GITHUB_TOKEN": "test-token",
                "GITHUB_REPOSITORY": "thntime/workbuddy2api-hub",
            }
            calls = []

            def api(method, url, token, payload=None):
                calls.append((method, url))
                if method == "GET" and url.endswith("/repos/thntime/workbuddy2api-hub"):
                    return {"has_issues": False}
                raise AssertionError("Issues 关闭时不应调用 %s %s" % (method, url))

            with redirect_stdout(io.StringIO()):
                rc = notify_sync_failure.notify(
                    "2.7.1", "https://example.test/actions/runs/1", env=env, api=api
                )
            self.assertEqual(rc, 0)
            with io.open(summary, encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("2.7.1", text)
            self.assertIn("https://example.test/actions/runs/1", text)
            self.assertEqual([call[0] for call in calls], ["GET"])

    def test_410_from_issue_api_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = os.path.join(tmp, "summary.md")
            env = {
                "GITHUB_STEP_SUMMARY": summary,
                "GITHUB_TOKEN": "test-token",
                "GITHUB_REPOSITORY": "thntime/workbuddy2api-hub",
            }

            def api(method, url, token, payload=None):
                raise urllib.error.HTTPError(url, 410, "Gone", {}, None)

            with redirect_stdout(io.StringIO()):
                rc = notify_sync_failure.notify(
                    "2.7.1", "https://example.test/actions/runs/1", env=env, api=api
                )
            self.assertEqual(rc, 0)
            with io.open(summary, encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("2.7.1", text)
            self.assertIn("https://example.test/actions/runs/1", text)


if __name__ == "__main__":
    unittest.main()
