# -*- coding: utf-8 -*-
"""同步上游脚本与失败通知的回归测试。

Run with: python tests/_test_sync_upstream.py
"""
import io
import os
import re
import subprocess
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
        self.assertIn("## v2.7.1.0", out)
        self.assertIn("## v2.6.1.1", out)
        self.assertLess(out.index("## v2.7.1"), out.index("## v2.6.1.1"))
        self.assertIn("- local fix", out)
        self.assertIn("- upstream release", out)

    def test_changelog_conflict_uses_four_part_top_and_keeps_common_tail(self):
        text = (
            "<<<<<<< HEAD\n"
            "## v2.8.3.2\n\n"
            "- local fix\n\n"
            "## v2.8.3.0\n"
            "=======\n"
            "## v2.8.4\n\n"
            "- upstream release\n\n"
            "## v2.8.3\n"
            ">>>>>>> upstream/main\n\n"
            "- shared release notes\n"
        )
        out = S.resolve_conflict_text("docs/CHANGELOG.md", text, "2.8.4")
        self.assertIn("## v2.8.4.0\n", out)
        self.assertNotRegex(out, r"(?m)^## v2\.8\.3$")
        self.assertLess(out.index("## v2.8.4.0"), out.index("## v2.8.3.2"))
        self.assertLess(out.index("## v2.8.3.2"), out.index("## v2.8.3.0"))
        self.assertIn("## v2.8.3.0\n\n- shared release notes", out)
        self.assertIn("- local fix", out)
        self.assertIn("- upstream release", out)

    def test_changelog_conflict_keeps_suffixed_local_heading_without_stale_base(self):
        # v2.8.5.8 的标题带后缀「· Phanthy …」；上游新段末尾又带回旧版
        # `## v2.8.5` 标题，不能把它留下变成空段，也不能删本地四段式标题。
        text = (
            "<<<<<<< HEAD\n"
            "## v2.8.5.8 · Phanthy 缓存命中与账号页信息密度\n"
            "=======\n"
            "## v2.8.6\n\n"
            "- upstream release\n\n"
            "## v2.8.5\n"
            ">>>>>>> v2.8.6\n"
            "\n"
            "- shared body\n"
        )
        out = S.resolve_conflict_text("docs/CHANGELOG.md", text, "2.8.6")
        self.assertIn("## v2.8.6.0\n", out)
        self.assertIn("## v2.8.5.8 · Phanthy 缓存命中与账号页信息密度\n", out)
        self.assertNotRegex(out, r"(?m)^## v2\.8\.5$")
        self.assertLess(out.index("## v2.8.6.0"), out.index("## v2.8.5.8"))
        self.assertIn("- upstream release", out)
        self.assertIn("- shared body", out)

    def test_deep_provider_conflict_keeps_local_phanthy_and_upstream_timing(self):
        text = (
            "\trealm := strings.ToLower(account.Realm)\n"
            "<<<<<<< HEAD\n"
            '\tif realm == "phanthy" {\n'
            "\t\treturn g.deepPhanthyProvider(w, r, account, route, body, model)\n"
            "=======\n"
            "\tvar pt *providerTiming\n"
            '\tif len(timing) > 0 && realm == "codearts" && route != "embeddings" {\n'
            "\t\tpt = timing[0]\n"
            ">>>>>>> v2.8.6\n"
            "\t}\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_provider.go", text, "2.8.6"
        )
        self.assertIn('if realm == "phanthy" {', out)
        self.assertIn("return g.deepPhanthyProvider(", out)
        self.assertIn("\t}\n\tvar pt *providerTiming\n", out)
        self.assertIn("pt = timing[0]\n\t}\n", out)
        self.assertEqual(out.count("{"), out.count("}"))
        self.assertNotIn("<<<<<<<", out)

    def test_deep_engine_conflict_keeps_oncontent_and_provider_done(self):
        text = (
            "\tvar first time.Duration\n"
            "<<<<<<< HEAD\n"
            "\twritten.onContent = func() {\n"
            "\t\tif first == 0 {\n"
            "\t\t\tfirst = time.Since(start)\n"
            "\t\t}\n"
            "\t}\n"
            "=======\n"
            "\tvar providerDone time.Time\n"
            ">>>>>>> v2.8.6\n"
            "\tvar providerErr *providerHTTPError\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go", text, "2.8.6"
        )
        self.assertIn("written.onContent = func() {", out)
        self.assertIn("var providerDone time.Time", out)
        self.assertLess(out.index("written.onContent"), out.index("var providerDone"))
        self.assertEqual(out.count("{"), out.count("}"))

    def test_deep_engine_conflict_keeps_upstream_trial_then_local_6004(self):
        text = (
            "<<<<<<< HEAD\n"
            "\t\tif out.upstreamCode == 6004 {\n"
            "\t\t\tsaw6004 = true\n"
            "\t\t\tif out.resetAt > 0 {\n"
            "\t\t\t\td.queueModelCap(a, model, out.resetAt, now, &pendingCaps)\n"
            "=======\n"
            "\t\tif chat && workBuddyTrialNotActivated(a.Realm, out) {\n"
            "\t\t\ttrialActivatedUIDs[a.UID] = true\n"
            "\t\t\tif g.activateIntlTrial(r.Context(), a.UID, a.Realm) {\n"
            "\t\t\t\tout = g.attempt(r.Context(), plan, emitFrame)\n"
            "\t\t\t\tattempted = out.kind != \"invalid_plan\"\n"
            "\t\t\t\tusage, status, final, contentType = out.Usage, out.status, out.Final, out.ContentType\n"
            ">>>>>>> v2.8.6\n"
            "\t\t\t}\n"
            "\t\t}\n"
            '\t\tif out.kind == "" {\n'
            "\t\t\tbreak\n"
            "\t\t}\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go", text, "2.8.6"
        )
        self.assertIn("workBuddyTrialNotActivated", out)
        self.assertIn("out.upstreamCode == 6004", out)
        self.assertLess(out.index("workBuddyTrialNotActivated"), out.index("out.upstreamCode == 6004"))
        self.assertIn("out = g.attempt(r.Context(), plan, emitFrame)", out)
        self.assertIn("d.queueModelCap(a, model, out.resetAt, now, &pendingCaps)", out)
        self.assertEqual(out.count("{"), out.count("}"))
        self.assertNotIn("<<<<<<<", out)

    def test_deep_engine_conflict_merges_local_retry_condition_and_provider_done(self):
        text = (
            "<<<<<<< HEAD\n"
            '\trow := deepRow(rid, lease, model, requested, kind, outcome, status, usage, start, first, streaming, len(input.Exclude) > 0 || fallbackFrom != "", effort)\n'
            '\tif fallbackFrom != "" {\n'
            '\t\trow["fallback_from"] = fallbackFrom\n'
            "\t}\n"
            "=======\n"
            "\trow := deepRow(rid, lease, model, requested, kind, outcome, status, usage, start, first, streaming, len(input.Exclude) > 0, effort, providerDone)\n"
            ">>>>>>> v2.8.6\n"
            "\tif chat {\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go", text, "2.8.6"
        )
        self.assertIn('len(input.Exclude) > 0 || fallbackFrom != "", effort, providerDone)', out)
        self.assertIn('row["fallback_from"] = fallbackFrom', out)
        self.assertEqual(out.count("row := deepRow("), 1)
        self.assertIn("\tif chat {\n", out)

    def test_expiring_priority_conflict_keeps_upstream_boundary_and_local_now(self):
        text = (
            "        now_ts = time.time()\n"
            "<<<<<<< HEAD\n"
            "        next_midnight = (now_cn.replace(hour=0, minute=0, second=0, microsecond=0)\n"
            "                         + datetime.timedelta(days=1)).timestamp()\n"
            "        secs_left = next_midnight - now_ts - 10\n"
            "=======\n"
            "        end_of_today = datetime.datetime(\n"
            "            now_cn.year, now_cn.month, now_cn.day, 23, 59, 59, tzinfo=self._CN_TZ\n"
            "        ).timestamp()\n"
            "        secs_left = int(end_of_today - now_ts)\n"
            ">>>>>>> v2.8.6\n"
            "        # Ensure we have room for two distinct today-expiring timestamps\n"
            "<<<<<<< HEAD\n"
            '        later_today = make_account("later-today", credits=self._today_credits(secs_left - 5, remain=5, now=now_ts))\n'
            '        soonest_today = make_account("soonest-today", credits=self._today_credits(max(20, secs_left // 2), remain=5, now=now_ts))\n'
            "=======\n"
            '        later_today = make_account("later-today", credits=self._today_credits(secs_left - 10, remain=5))\n'
            '        soonest_today = make_account("soonest-today", credits=self._today_credits(max(20, secs_left // 2), remain=5))\n'
            ">>>>>>> v2.8.6\n"
            "        soonest_today.reserve_credits = 1000\n"
        )
        out = S.resolve_conflict_text("tests/_test_expiring_priority.py", text, "2.8.6")
        self.assertIn("end_of_today = datetime.datetime(", out)
        self.assertIn("secs_left = int(end_of_today - now_ts)", out)
        self.assertNotIn("next_midnight", out)
        self.assertIn("secs_left - 10, remain=5, now=now_ts))", out)
        self.assertEqual(out.count("now=now_ts"), 2)
        self.assertNotIn("<<<<<<<", out)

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

    def test_readme_overlay_handles_v279_rewritten_layout(self):
        # 上游 v2.7.8 重写 README：小标题改名，Star History 不再用二级标题。
        upstream = (
            "## 一、快速启动\n\n"
            "### 2. Docker / NAS 部署\n\n"
            "**一键脚本**：\n\n"
            "```bash\n"
            "# 直连 GitHub：\n"
            "curl -fsSL https://raw.githubusercontent.com/niyouqianma/workbuddy2api-hub/main/quick-deploy.sh | bash\n"
            "```\n\n"
            "## 二、双内核与回退\n\n"
            "正文。\n\n"
            "## 六、致谢与免责声明\n\n"
            "**免责声明**：测试。\n\n"
            '<p align="center">\n'
            '  <a href="https://star-history.com/#niyouqianma/workbuddy2api-hub&Date">\n'
            '    <img src="https://api.star-history.com/svg?repos=niyouqianma/workbuddy2api-hub&type=Date" '
            'alt="Star History Chart" width="760">\n'
            "  </a>\n"
            "</p>\n"
        )
        out = S.apply_readme_overlay(upstream, "README.md")
        self.assertIn("**一键脚本**：", out)
        self.assertIn("本仓库是私有仓库", out)
        self.assertIn("git clone https://github.com/thntime/workbuddy2api-hub.git", out)
        self.assertNotIn("curl -fsSL", out)
        self.assertIn(
            "## 二、双内核与回退\n\n> 本仓库为私有自用分支，仅供个人使用。\n\n正文。",
            out,
        )
        self.assertNotIn("star-history.com", out)
        self.assertEqual(out, S.apply_readme_overlay(out, "README.md"))

    def test_readme_en_overlay_handles_v279_rewritten_layout(self):
        upstream = (
            "## 1. Quick Start\n\n"
            "### 1.2 Docker / NAS Deployment\n\n"
            "**One-line script**:\n\n"
            "```bash\n"
            "curl -fsSL https://raw.githubusercontent.com/niyouqianma/workbuddy2api-hub/main/quick-deploy.sh | bash\n"
            "```\n\n"
            "## 2. Dual Engines & Rollback\n\n"
            "Body.\n\n"
            '<p align="center">\n'
            '  <a href="https://star-history.com/#niyouqianma/workbuddy2api-hub&Date">\n'
            '    <img src="https://api.star-history.com/svg?repos=niyouqianma/workbuddy2api-hub&type=Date" '
            'alt="Star History Chart" width="760">\n'
            "  </a>\n"
            "</p>\n"
        )
        out = S.apply_readme_overlay(upstream, "README_EN.md")
        self.assertIn("**One-line script**:", out)
        self.assertIn("This repository is private", out)
        self.assertIn("git clone https://github.com/thntime/workbuddy2api-hub.git", out)
        self.assertNotIn("curl -fsSL", out)
        self.assertIn(
            "## 2. Dual Engines & Rollback\n\n> This is a private personal fork; for personal use only.\n\nBody.",
            out,
        )
        self.assertNotIn("star-history.com", out)
        self.assertEqual(out, S.apply_readme_overlay(out, "README_EN.md"))

    def test_overlay_fails_when_anchor_missing(self):
        with self.assertRaises(SystemExit) as caught:
            S.apply_readme_overlay("nothing local here", "README.md")
        self.assertIn("README.md", str(caught.exception))

    def test_sync_readme_suite_count_follows_the_test_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "tests"))
            for name in ("_test_a.py", "_test_b.py", "_test_c.js"):
                io.open(os.path.join(tmp, "tests", name), "w").close()
            with io.open(os.path.join(tmp, "README.md"), "w",
                         encoding="utf-8", newline="\n") as handle:
                handle.write("- 386 个套件：291 个 Python + 95 个 JS\n")
            with io.open(os.path.join(tmp, "README_EN.md"), "w",
                         encoding="utf-8", newline="\n") as handle:
                handle.write("- **386 test suites**: 291 Python + 95 JS\n")
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                changed = S.sync_readme_suite_count()
                again = S.sync_readme_suite_count()
            finally:
                os.chdir(old_cwd)
            self.assertEqual(changed, ["README.md", "README_EN.md"])
            self.assertEqual(again, [])
            with io.open(os.path.join(tmp, "README.md"), encoding="utf-8") as handle:
                self.assertIn("3 个套件：2 个 Python + 1 个 JS", handle.read())
            with io.open(os.path.join(tmp, "README_EN.md"), encoding="utf-8") as handle:
                self.assertIn("**3 test suites**: 2 Python + 1 JS", handle.read())


class LocalSemanticFixTests(unittest.TestCase):
    def _write_engine(self, tmp, text):
        directory = os.path.join(tmp, "gateway", "cmd", "wb-gateway")
        os.makedirs(directory)
        path = os.path.join(directory, "deep_engine.go")
        with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path

    def test_provider_first_measurement_is_replayed_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_engine(
                tmp, "\twritten.onContent = func() {}\n" + S.PROVIDER_FIRST_ELSE_OLD
            )
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_provider_first_measurement()
                again = S.ensure_provider_first_measurement()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["gateway/cmd/wb-gateway/deep_engine.go"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertIn(
                'a.Realm == "raccoon" || a.Realm == "quwork" || a.Realm == "phanthy"',
                merged,
            )
            self.assertIn("first = timing.first", merged)
            self.assertEqual(merged.count("first = 0"), 1)

    def test_provider_first_measurement_fails_when_else_anchor_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_engine(
                tmp,
                "\twritten.onContent = func() {}\n"
                "\t} else {\n\t\tfirst = 0\n\t}\n",
            )
            old = os.getcwd()
            try:
                os.chdir(tmp)
                with self.assertRaises(SystemExit) as caught:
                    S.ensure_provider_first_measurement()
            finally:
                os.chdir(old)
            self.assertIn("首字计时语义块", str(caught.exception))


class MergeFlowTests(unittest.TestCase):
    def test_cmd_merge_stages_resolved_conflicts_and_commits(self):
        """解完冲突必须 git add，否则索引仍标 UU，后续未合并检查会误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            def run(*args):
                return subprocess.run(
                    ["git", *args], cwd=tmp, check=True,
                    capture_output=True, text=True, encoding="utf-8",
                ).stdout.strip()

            run("init", "-q")
            run("checkout", "-q", "-b", "main")
            run("config", "user.name", "Sync Test")
            run("config", "user.email", "sync-test@example.com")
            run("config", "commit.gpgsign", "false")
            os.makedirs(os.path.join(tmp, "docs"))
            changelog = os.path.join(tmp, "docs", "CHANGELOG.md")
            with io.open(changelog, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("## v1.0.0\n\n- base\n")
            run("add", "docs/CHANGELOG.md")
            run("commit", "-q", "-m", "base")

            run("checkout", "-q", "-b", "upstream-release")
            with io.open(changelog, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("## v9.9.9\n\n- upstream\n")
            run("commit", "-qam", "upstream")
            upstream_sha = run("rev-parse", "HEAD")
            run("tag", "v9.9.9")
            run("update-ref", "refs/remotes/upstream/main", upstream_sha)

            run("checkout", "-q", "main")
            with io.open(changelog, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("## v1.0.1-local\n\n- local\n")
            run("commit", "-qam", "local")

            old_cwd = os.getcwd()
            old_rules = S.CONFLICT_RULES
            try:
                os.chdir(tmp)
                S.CONFLICT_RULES = {"docs/CHANGELOG.md": []}
                with redirect_stdout(io.StringIO()):
                    rc = S.cmd_merge()
            finally:
                S.CONFLICT_RULES = old_rules
                os.chdir(old_cwd)

            self.assertEqual(rc, 0)
            parents = run("log", "-1", "--format=%P").split()
            self.assertEqual(len(parents), 2, "应生成合并提交")
            self.assertEqual(run("diff", "--name-only", "--diff-filter=U"), "")
            self.assertEqual(run("status", "--porcelain"), "")
            with io.open(changelog, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertIn("## v9.9.9", merged)
            self.assertIn("## v1.0.1-local", merged)
            message = run("log", "-1", "--format=%B")
            self.assertIn("自动合并上游 v9.9.9", message)
            self.assertIn("Merge upstream v9.9.9", message)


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
