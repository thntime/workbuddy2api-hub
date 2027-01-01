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


def conflict(ours, theirs, tag="v2.8.7"):
    return "<<<<<<< HEAD\n" + ours + "=======\n" + theirs + ">>>>>>> " + tag + "\n"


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
        # v2.8.5.8 的标题带说明后缀；上游新段末尾又带回旧版
        # `## v2.8.5` 标题，不能把它留下变成空段，也不能删本地四段式标题。
        text = (
            "<<<<<<< HEAD\n"
            "## v2.8.5.8 · 账号页信息密度\n"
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
        self.assertIn("## v2.8.5.8 · 账号页信息密度\n", out)
        self.assertNotRegex(out, r"(?m)^## v2\.8\.5$")
        self.assertLess(out.index("## v2.8.6.0"), out.index("## v2.8.5.8"))
        self.assertIn("- upstream release", out)
        self.assertIn("- shared body", out)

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

    def test_deep_engine_conflict_adds_agent_models_to_gofmt_fields(self):
        ours = (
            "\tDefault           string                       `json:\"default_realm\"`\n"
            "\tAliases           map[string]string            `json:\"aliases\"`\n"
            "\tPrompt            string                       `json:\"prompt\"`\n"
            "\tFreeModels        []string                     `json:\"free_models,omitempty\"`\n"
            "\tFreeModelsByRealm map[string][]string          `json:\"free_models_by_realm,omitempty\"`\n"
        )
        theirs = (
            "\tDefault       string                       `json:\"default_realm\"`\n"
            "\tAliases       map[string]string            `json:\"aliases\"`\n"
            "\tAgentModels   []string                     `json:\"agent_models,omitempty\"`\n"
            "\tPrompt        string                       `json:\"prompt\"`\n"
            "\tFreeModels        []string            `json:\"free_models,omitempty\"`\n"
            "\tFreeModelsByRealm map[string][]string `json:\"free_models_by_realm,omitempty\"`\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go", conflict(ours, theirs), "2.8.7"
        )
        self.assertIn('\tAgentModels       []string                     `json:"agent_models,omitempty"`\n', out)
        self.assertEqual(out.count("\tAgentModels"), 1)
        self.assertLess(out.index("\tAliases"), out.index("\tAgentModels"))
        self.assertLess(out.index("\tAgentModels"), out.index("\tPrompt"))
        self.assertIn("\tFreeModelsByRealm map[string][]string          `json:\"free_models_by_realm,omitempty\"`\n", out)

    def test_deep_engine_conflict_v290_keeps_effort_truncation_and_retry_cap(self):
        ours1 = (
            "\t\tif provider {\n"
            "\t\t\teffort = providerRequestEffort(routeName, body)\n"
            "\t\t}\n"
        )
        theirs1 = "\t\tvar providerTruncated string\n"
        out1 = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(ours1, theirs1, "v2.9.0"),
            "2.9.0",
        )
        self.assertIn("providerRequestEffort(routeName, body)", out1)
        self.assertIn("var providerTruncated string", out1)
        self.assertEqual(out1, ours1 + theirs1)

        ours2 = (
            "\t\t\t\t} else if a.Realm == \"raccoon\" || a.Realm == \"quwork\" {\n"
            "\t\t\t\t\t// local timing comment\n"
            "\t\t\t\t\tproviderDone = time.Time{}\n"
        )
        theirs2 = (
            "\t\t\t\t\tif timing.truncatedToolCall != \"\" {\n"
            "\t\t\t\t\t\tproviderTruncated = timing.truncatedToolCall\n"
            "\t\t\t\t\t}\n"
        )
        out2 = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(ours2, theirs2, "v2.9.0"),
            "2.9.0",
        )
        self.assertEqual(out2, theirs2 + ours2)
        self.assertLess(out2.index("timing.truncatedToolCall"),
                        out2.index("else if a.Realm"))

        ours3 = (
            "\t\tretryPreEmit := chat && (status == 401 || out.kind == \"dial_error\" || out.kind == \"header_timeout\" ||\n"
            "\t\t\ta.Realm == \"quwork\" && out.kind == \"http_error\" && status == 403)\n"
            "\t\tif (status == 429 || retry5xx || retryPreEmit) && r.Context().Err() == nil && written.status == 0 && len(usage) == 0 && len(input.Exclude) < 2 && (len(cfg.Accounts) > 1 || candidateIndex+1 < len(candidates)) {\n"
        )
        theirs3 = (
            "\t\tretryPreEmit := chat && (status == 401 || out.kind == \"dial_error\" || out.kind == \"header_timeout\")\n"
            "\t\tif (status == 429 || retry5xx || retryPreEmit) && r.Context().Err() == nil && written.status == 0 && len(usage) == 0 && len(input.Exclude) < deepRetryCap(len(cfg.Accounts), status == 429 || retryPreEmit) && (len(cfg.Accounts) > 1 || candidateIndex+1 < len(candidates)) {\n"
        )
        out3 = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(ours3, theirs3, "v2.9.0"),
            "2.9.0",
        )
        self.assertIn('a.Realm == "quwork" && out.kind == "http_error" && status == 403', out3)
        self.assertIn("len(input.Exclude) < deepRetryCap(len(cfg.Accounts), status == 429 || retryPreEmit)", out3)
        self.assertNotIn("len(input.Exclude) < 2", out3)
        self.assertEqual(out3.count("retryPreEmit :="), 1)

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

    def test_accounts_conflict_keeps_created_flag_and_path_lock(self):
        ours = (
            "                self.accounts.append(account)\n"
            "                created = True\n"
            '            if os.environ.get("WB_GO_PARENT") == "1":\n'
            "                account.save(self.dir, replace_credentials=True)\n"
        )
        theirs = (
            "                idx = -1\n"
            "            with _account_path_lock(self.dir, account.uid):\n"
            "                if existing is not None:\n"
            "                    self.accounts[idx] = account\n"
            "                else:\n"
            "                    self.accounts.append(account)\n"
            "                try:\n"
            "                    account.save(self.dir)\n"
            "                except Exception:\n"
            "                    raise\n"
            "                if existing is not None and existing is not account:\n"
            "                    existing._retired = True\n"
        )
        out = S.resolve_conflict_text(
            "backend/wb_accounts.py", conflict(ours, theirs), "2.8.7"
        )
        self.assertIn("created = True\n", out)
        self.assertIn("                    self.accounts.append(account)\n"
                      "                    created = True\n", out)
        self.assertIn("with _account_path_lock(self.dir, account.uid):", out)
        self.assertIn("existing._retired = True", out)
        self.assertNotIn("<<<<<<<", out)

    def test_accounts_remove_conflict_keeps_rotation_sync(self):
        ours = (
            "            account.delete()\n"
            "            self.accounts.remove(account)\n"
            "            removed = True\n"
            "        if removed:\n"
            "            try:\n"
            "                wb_settings.remove_account_from_rotation_keys(self.dir, uid)\n"
            "            except Exception as exc:\n"
            '                self.log("rotation list sync on remove failed for %s: %s"\n'
            '                         % (str(uid or "")[:8], exc))\n'
            "        return removed\n"
        )
        theirs = (
            "            with _account_path_lock(self.dir, uid):\n"
            "                account._retired = True\n"
            "                account.delete()\n"
            "                self.accounts.remove(account)\n"
            "            return True\n"
        )
        out = S.resolve_conflict_text(
            "backend/wb_accounts.py", conflict(ours, theirs), "2.8.7"
        )
        self.assertIn("with _account_path_lock(self.dir, uid):", out)
        self.assertIn("account._retired = True", out)
        self.assertIn("removed = True", out)
        self.assertIn("wb_settings.remove_account_from_rotation_keys(self.dir, uid)", out)
        self.assertIn("        return removed\n", out)
        self.assertNotIn("            return True\n", out)
        self.assertLess(out.index("account._retired = True"), out.index("removed = True"))

    def test_codearts_conflict_keeps_file_lock_and_strict_refresh(self):
        ours1 = (
            "@contextlib.contextmanager\n"
            "def _refresh_file_lock(acct):\n"
            '    folder = os.path.join(accounts_path(acct.pool.accounts_dir), ".locks")\n'
            "    yield\n"
            "\n"
            "def _read_auth_file(acct):\n"
            '    path = acct.auth.get("_path") or os.path.join(\n'
            "        accounts_path(acct.pool.accounts_dir), _auth_filename(acct.uid))\n"
            "    try:\n"
            "        return data if isinstance(data, dict) else None\n"
            "    except Exception:\n"
            "        return None\n"
            "\n"
            "def _ensure_token(acct, force=False, failed_token=None):\n"
        )
        theirs1 = "def _ensure_token(acct, force=False, failed_token=None, strict_refresh=False):\n"
        out1 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours1, theirs1), "2.8.7"
        )
        self.assertIn("isinstance(directory, (str, bytes, os.PathLike))", out1)
        self.assertIn("def _ensure_token(acct, force=False, failed_token=None, strict_refresh=False):", out1)
        self.assertIn("def _read_auth_file(acct):\n    try:\n        path =", out1)
        self.assertNotIn("def _ensure_token(acct, force=False, failed_token=None):", out1)

        ours2 = (
            "            return\n"
            "        with _refresh_file_lock(acct):\n"
            "            # 另一个进程可能刚刷新过：拿锁后先重读磁盘，已换过就直接用。\n"
            "            disk = _read_auth_file(acct)\n"
            '            if disk and (disk.get("cloud_dragon_token") != acct.auth.get("cloud_dragon_token")\n'
            '                         or disk.get("refresh_token") != acct.auth.get("refresh_token")):\n'
            "                acct.auth.update(disk)\n"
            "                if (failed_token and acct.auth.get(\"cloud_dragon_token\") != failed_token\n"
            "                        and not acct.expired()):\n"
            "                    return\n"
            "                if not force and not acct.expiring_soon() and not acct.expired():\n"
            "                    return\n"
            "            try:\n"
            "                token = refresh_token_for(acct.auth, proxy=acct.proxy)\n"
            "            except CodeArtsAuthError as exc:\n"
            "                acct.needs_relogin = True\n"
            "                acct.pool.note_auth_failure(acct, str(exc))\n"
            "                raise\n"
            "            except CodeArtsError:\n"
            "                if force or acct.expired():\n"
            "                    raise\n"
            "                return\n"
            "            acct.update_auth(token)\n"
        )
        theirs2 = (
            "            return False\n"
            "        try:\n"
            "            token = refresh_token_for(acct.auth, proxy=acct.proxy)\n"
            "        except CodeArtsError:\n"
            "            if force or strict_refresh or acct.expired():\n"
            "                raise\n"
            "            return False\n"
            "        acct.update_auth(token)\n"
            "        return True\n"
        )
        out2 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours2, theirs2), "2.8.7"
        )
        self.assertIn("with _refresh_file_lock(acct):", out2)
        self.assertIn("            return False\n        with _refresh_file_lock(acct):", out2)
        self.assertIn("if force or strict_refresh or acct.expired():", out2)
        self.assertEqual(out2.count("                    return True\n"), 2)
        self.assertTrue(out2.rstrip("\n").endswith("acct.update_auth(token)\n            return True"))
        self.assertNotIn("                return\n", out2)

    def test_catalog_metadata_conflict_uses_realm_scope(self):
        ours = (
            '\tif strings.EqualFold(id, "glm-5.3-flash") && !catalogBool(meta["quwork"]) {\n'
            "\t\tvision = false\n"
        )
        theirs = (
            "\tswitch strings.ToLower(strings.TrimSpace(realm)) {\n"
            '\tcase "cn", "intl":\n'
            '\t\tif strings.EqualFold(id, "glm-5.3-flash") {\n'
            "\t\t\tvision = false\n"
            "\t\t}\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/catalog_metadata.go", conflict(ours, theirs), "2.8.7"
        )
        self.assertIn('switch strings.ToLower(strings.TrimSpace(realm)) {', out)
        self.assertIn('case "cn", "intl":', out)
        self.assertNotIn('meta["quwork"]', out)
        self.assertNotIn("<<<<<<<", out)

    def test_dashboard_conflict_keeps_quwork_and_upstream_rc_v2(self):
        ours1 = (
            '  const tQw = document.getElementById("tabQuwork");\n'
            '  if(tIntl) tIntl.className = "realm-card" + (isIntlView ? " active" : "");\n'
            '  if(tCn) tCn.className = "realm-card" + (isCnView ? " active" : "");\n'
        )
        theirs1 = (
            '  if(tIntl) tIntl.className = "realm-card rc-v2" + (isIntlView ? " active" : "");\n'
            '  if(tCn) tCn.className = "realm-card rc-v2" + (isCnView ? " active" : "");\n'
        )
        out1 = S.resolve_conflict_text("frontend/dashboard.html", conflict(ours1, theirs1), "2.8.7")
        self.assertIn('const tQw = document.getElementById("tabQuwork");', out1)
        self.assertEqual(out1.count("rc-v2"), 2)
        self.assertIn("tabQuwork", out1)

        ours2 = (
            "  if(tQw){\n"
            '    tQw.style.display = qwEnabled ? "" : "none";\n'
            '    tQw.className = "realm-card" + (isQuworkView ? " active" : "");\n'
            "  }\n"
            '  const vbIntl = document.getElementById("tabIntlViewBadge");\n'
            '  if(vbIntl) vbIntl.style.display = isIntlView ? "inline-block" : "none";\n'
            '  const vbQw = document.getElementById("tabQuworkViewBadge");\n'
            '  if(vbQw) vbQw.style.display = isQuworkView ? "inline-block" : "none";\n'
        )
        out2 = S.resolve_conflict_text("frontend/dashboard.html", conflict(ours2, ""), "2.8.7")
        self.assertIn('tQw.className = "realm-card rc-v2"', out2)
        self.assertNotIn("vbIntl", out2)
        self.assertIn("vbQw", out2)

        ours3 = (
            '      const active = (r === "intl" && isIntlView) || (r === "quwork" && isQuworkView);\n'
            '      if(r === "quwork"){\n'
            "        btn.hidden = !qwEnabled;\n"
            "      }\n"
        )
        theirs3 = (
            "      const enabled = enabledRealms.includes(r);\n"
            '      const active = enabled && ((r === "intl" && isIntlView) || (r === "raccoon" && isRaccoonView));\n'
            "      btn.hidden = !enabled;\n"
            "      btn.style.display = enabled ? \"\" : \"none\";\n"
            "      btn.classList.toggle(\"active\", active);\n"
            "      btn.setAttribute(\"aria-pressed\", active ? \"true\" : \"false\");\n"
        )
        out3 = S.resolve_conflict_text("frontend/dashboard.html", conflict(ours3, theirs3), "2.8.7")
        self.assertIn("enabledRealms.includes(r)", out3)
        self.assertIn('(r === "quwork" && isQuworkView)', out3)
        self.assertIn('btn.style.display = enabled ? "" : "none";', out3)
        self.assertIn("active ? \"true\" : \"false\"", out3)
        self.assertLess(out3.index("btn.hidden = !enabled;"),
                        out3.index("const active = enabled &&"))

        ours4 = (
            "  if(elRacKey) elRacKey.textContent = racKeys + ' 个 Key';\n"
            '  const elQwKey = document.getElementById("tabQuworkKeyBadge");\n'
            "  if(elQwKey) elQwKey.textContent = qwKeys + ' 个 Key';\n"
        )
        theirs4 = "  if(elRacKey) elRacKey.textContent = racKeys + ' 个';\n"
        out4 = S.resolve_conflict_text("frontend/dashboard.html", conflict(ours4, theirs4), "2.8.7")
        self.assertIn("racKeys + ' 个'", out4)
        self.assertIn("qwKeys + ' 个'", out4)
        self.assertNotIn("个 Key", out4)

        ours5 = (
            "  if(tab === 'api' && prevTab !== 'api' && PANEL_READY\n"
            "      && typeof loadSettings === 'function'){\n"
            "    try { loadSettings(false, {deferSecondary: true}); } catch(e){}\n"
        )
        theirs5 = (
            "  if(tab === 'gateway' && typeof initAcctColResize === 'function'){\n"
            "    var runModelResize = function(){ initAcctColResize('models'); };\n"
            "    if(typeof requestAnimationFrame === 'function') requestAnimationFrame(runModelResize);\n"
            "    else runModelResize();\n"
        )
        out5 = S.resolve_conflict_text("frontend/dashboard.html", conflict(ours5, theirs5), "2.8.7")
        self.assertIn("loadSettings(false, {deferSecondary: true})", out5)
        self.assertIn("initAcctColResize('models')", out5)
        self.assertEqual(out5.count("  }\n"), 1)
        self.assertLess(out5.index("loadSettings"), out5.index("initAcctColResize"))

        ours6 = (
            "    quwork: {\n"
            "      boxId: 'quworkAccounts',\n"
            "      resetBtnId: 'resetQuworkColWidths'\n"
            "    }\n"
            "  };\n"
            "  var lastResizedAt = { wb: 0, raccoon: 0, codearts: 0, quwork: 0 };\n"
        )
        theirs6 = (
            "    models: {\n"
            "      boxId: 'gatewayModelsSection',\n"
            "      resetBtnId: 'resetModelColWidths'\n"
            "    }\n"
            "  };\n"
            "  var lastResizedAt = { wb: 0, raccoon: 0, codearts: 0, models: 0 };\n"
        )
        out6 = S.resolve_conflict_text("frontend/dashboard.html", conflict(ours6, theirs6), "2.8.7")
        self.assertIn("    quwork: {", out6)
        self.assertIn("    models: {", out6)
        self.assertIn("resetQuworkColWidths'", out6)
        self.assertIn("resetModelColWidths'", out6)
        self.assertIn("    },\n    models: {", out6)
        self.assertIn("quwork: 0, models: 0 };", out6)
        self.assertEqual(out6.count("var lastResizedAt"), 1)

    def test_accounts_conflict_v288_keeps_rotation_sync_with_new_path_lock(self):
        ours1 = (
            "        created = False\n"
            "        with self._lock:\n"
            "            existing = self.get(account.uid)\n"
        )
        theirs1 = (
            "        # Outermost per-uid _account_path_lock (RLock) serializes file write + pool list\n"
            "        # swap against concurrent add/remove of the SAME uid. pool._lock is only held\n"
            "        # briefly inside for list reads/writes, NEVER across flock/save IO waits.\n"
            "        with _account_path_lock(self.dir, account.uid):\n"
            "            with self._lock:\n"
            "                existing = self.get(account.uid)\n"
        )
        out1 = S.resolve_conflict_text(
            "backend/wb_accounts.py", conflict(ours1, theirs1), "2.8.8"
        )
        self.assertIn("with _account_path_lock(self.dir, account.uid):", out1)
        self.assertNotIn("created = False", out1)

        ours2 = (
            "                    created = True\n"
            "                try:\n"
            "                    account.save(self.dir)\n"
            "        if created:\n"
            "            try:\n"
            "                wb_settings.add_account_to_rotation_keys(\n"
            '                    self.dir, account.uid, getattr(account, "realm", ""))\n'
            "            except Exception as exc:\n"
            '                self.log("rotation list sync on add failed for %s: %s"\n'
            '                         % (str(getattr(account, "uid", ""))[:8], exc))\n'
            "        return account\n"
            "    def remove(self, uid):\n"
            "        removed = False\n"
            "        if removed:\n"
            "            try:\n"
            "                wb_settings.remove_account_from_rotation_keys(self.dir, uid)\n"
            "        return removed\n"
        )
        theirs2 = (
            "                if prev is not None and prev is not account:\n"
            "                    prev._retired = True\n"
            "        self.apply_proxy_slots()\n"
            "        self.apply_reserve_credits()\n"
            "        self.apply_expiring_window()\n"
            "        return account\n"
            "\n"
            "    def remove(self, uid):\n"
            "        with _account_path_lock(self.dir, uid):\n"
            "            with self._lock:\n"
            "                account = self.get(uid)\n"
            "            if account is None:\n"
            "                return False\n"
            "            account._retired = True\n"
            "            with self._lock:\n"
            "                self.accounts[:] = [a for a in self.accounts if a.uid != uid]\n"
            "            return True\n"
        )
        out2 = S.resolve_conflict_text(
            "backend/wb_accounts.py", conflict(ours2, theirs2), "2.8.8"
        )
        self.assertIn("if existing is None:", out2)
        self.assertIn("wb_settings.add_account_to_rotation_keys(", out2)
        self.assertIn("wb_settings.remove_account_from_rotation_keys(self.dir, uid)", out2)
        self.assertNotIn("created = True", out2)
        self.assertNotIn("<<<<<<<", out2)
        self.assertLess(out2.index("self.apply_expiring_window()"),
                        out2.index("wb_settings.add_account_to_rotation_keys("))
        self.assertIn("        return True\n", out2)

    def test_codearts_conflict_v288_keeps_state_fields_and_file_lock(self):
        ours1 = (
            '                "checkin": acct.checkin,\n'
            '                "credits_remain": acct._credit_remain,\n'
            '                "credits_at": acct._credit_at,\n'
            "            })\n"
        )
        theirs1 = (
            "        with self._state_io_lock:\n"
            "            for acct in accounts:\n"
            "                items.append({\n"
            '                    "checkin": acct.checkin,\n'
            '                    "note": acct.note,\n'
            '                    "model_unusable": {mid: [reason, at]\n'
            "                                       for mid, (reason, at) in acct.model_unusable.items()},\n"
            "                })\n"
        )
        out1 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours1, theirs1), "2.8.8"
        )
        self.assertIn("with self._state_io_lock:", out1)
        self.assertIn('"next_checkin_at": acct.next_checkin_at,', out1)
        self.assertIn('"credits_remain": acct._credit_remain,', out1)
        self.assertIn('"credits_at": acct._credit_at,', out1)

        ours2 = (
            "        self.save_state()\n"
            "        try:\n"
            "            wb_settings.add_account_to_rotation_keys(\n"
            "                self.accounts_dir, acct.uid, \"codearts\")\n"
            "        except Exception:\n"
            "            pass\n"
        )
        theirs2 = (
            "        with self._lifecycle_lock:\n"
            "            acct = CodeArtsAccount(auth, self)\n"
            "            if existing is None:\n"
            "                self.save_state()\n"
            "                self.apply_proxy_slots()\n"
            "                return acct\n"
            "    def remove(self, uid):\n"
            "        with self._lifecycle_lock:\n"
            "            delete_auth(self.accounts_dir, uid)\n"
            "            self.save_state()\n"
            "            return True\n"
        )
        out2 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours2, theirs2), "2.8.8"
        )
        self.assertIn("with self._lifecycle_lock:", out2)
        self.assertIn("wb_settings.add_account_to_rotation_keys(", out2)
        self.assertIn("wb_settings.remove_account_from_rotation_keys(self.accounts_dir, uid)", out2)
        self.assertNotIn("<<<<<<<", out2)

        ours3 = (
            "@contextlib.contextmanager\n"
            "def _refresh_file_lock(acct):\n"
            "    yield\n"
            "\n"
            "\n"
            "def _read_auth_file(acct):\n"
            "    return None\n"
        )
        theirs3 = (
            'def _adopt_newer_disk_auth(acct, failed_token=""):\n'
            "    return True\n"
        )
        out3 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours3, theirs3), "2.8.8"
        )
        self.assertIn("def _refresh_file_lock(acct):", out3)
        self.assertIn("def _read_auth_file(acct):", out3)
        self.assertIn("def _adopt_newer_disk_auth(acct, failed_token=\"\"):", out3)
        self.assertIn("return None\n\n\ndef _adopt_newer_disk_auth", out3)

        ours4 = (
            "        with _refresh_file_lock(acct):\n"
            "            disk = _read_auth_file(acct)\n"
            "            return True\n"
        )
        theirs4 = (
            '        current_rt = str(acct.auth.get("refresh_token") or "")\n'
            '        uncertain_rt = getattr(acct, "_refresh_uncertain_rt", "")\n'
            "        if auth_error is None:\n"
            "            acct.update_auth(token)\n"
            "            return True\n"
            "    # 走出 _refresh_lock 后才调用 note_auth_failure（锁序无 _refresh_lock -> pool._lock）。\n"
            "    acct.pool.note_auth_failure(acct, str(auth_error))\n"
            "    raise auth_error\n"
        )
        out4 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours4, theirs4), "2.8.8"
        )
        self.assertIn("        with _refresh_file_lock(acct):\n", out4)
        self.assertIn("            disk = _read_auth_file(acct)\n", out4)
        self.assertIn('            current_rt = str(acct.auth.get("refresh_token") or "")\n', out4)
        self.assertIn('            uncertain_rt = getattr(acct, "_refresh_uncertain_rt", "")\n', out4)
        self.assertIn("            if auth_error is None:\n", out4)
        self.assertIn("    acct.pool.note_auth_failure(acct, str(auth_error))\n", out4)
        self.assertIn("    raise auth_error\n", out4)
        # 与上游约定一致：只有本调用真的刷新成功才返回 True；采纳磁盘上的
        # 新凭证（另一个进程已刷新）属于「没刷新」，返回 False。
        self.assertEqual(out4.count("                    return False\n"), 2)

    def test_codearts_conflict_v290_keeps_credit_snapshot_and_limit_reasons(self):
        out1 = S.resolve_conflict_text(
            "backend/wb_codearts.py",
            conflict(
                '            self.last_error = ""\n'
                "        self.pool.save_state()\n",
                "            if self.cool_until <= time.time():\n"
                '                self.last_error = ""\n',
                "v2.9.0",
            ),
            "2.9.0",
        )
        self.assertIn("if self.cool_until <= time.time():", out1)
        self.assertTrue(out1.endswith("        self.pool.save_state()\n"))
        self.assertEqual(
            out1,
            "            if self.cool_until <= time.time():\n"
            '                self.last_error = ""\n'
            "        self.pool.save_state()\n",
        )

        ours2 = (
            '            raw_credit = entry.get("credits_remain")\n'
            "            if raw_credit is not None and not isinstance(raw_credit, bool):\n"
            "                try:\n"
            "                    acct._credit_remain = float(raw_credit)\n"
            "                except (TypeError, ValueError):\n"
            "                    acct._credit_remain = None\n"
            "            try:\n"
            '                acct._credit_at = float(entry.get("credits_at") or 0.0)\n'
            "            except (TypeError, ValueError):\n"
            "                acct._credit_at = 0.0\n"
        )
        theirs2 = '            acct.credit_exhausted_streak = int(entry.get("credit_exhausted_streak") or 0)\n'
        out2 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours2, theirs2, "v2.9.0"), "2.9.0"
        )
        self.assertIn('acct._credit_remain = float(raw_credit)', out2)
        self.assertIn('acct.credit_exhausted_streak = int(entry.get("credit_exhausted_streak") or 0)', out2)

        ours3 = (
            "                acct.mark_credit_exhausted()\n"
            "                cooldown = pool.config.get(\n"
        )
        theirs3 = "                base = float(pool.config.get(\n"
        out3 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours3, theirs3, "v2.9.0"), "2.9.0"
        )
        self.assertIn("acct.mark_credit_exhausted()", out3)
        self.assertIn("base = float(pool.config.get(", out3)
        self.assertNotIn("cooldown = pool.config.get(", out3)
        self.assertLess(out3.index("mark_credit_exhausted"), out3.index("base = float"))

        ours4 = "    limit_reasons = []\n"
        theirs4 = "    credit_cooled_until = []\n    other_cooled = False\n"
        out4 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours4, theirs4, "v2.9.0"), "2.9.0"
        )
        self.assertIn("limit_reasons = []", out4)
        self.assertIn("credit_cooled_until = []", out4)
        self.assertIn("other_cooled = False", out4)

        ours5 = (
            "        elif acct.cool_until > now:\n"
            '            reasons.append("%s 冷却中：%s" % (acct.nickname, acct.last_error or "稍后重试"))\n'
            "        elif wb_outlet_limits.guard_reason(acct, model):\n"
            "            reason = wb_outlet_limits.guard_reason(acct, model)\n"
            '            text = "%s 已达%s（本地限额）" % (\n'
            "                acct.nickname,\n"
            "                wb_outlet_limits.REASON_LABELS.get(reason, reason))\n"
            "            reasons.append(text)\n"
            "            limit_reasons.append(text)\n"
        )
        out5 = S.resolve_conflict_text(
            "backend/wb_codearts.py", conflict(ours5, "", "v2.9.0"), "2.9.0"
        )
        self.assertTrue(out5.startswith("        elif wb_outlet_limits.guard_reason(acct, model):\n"))
        self.assertIn("limit_reasons.append(text)", out5)
        # 旧 cool_until 分支不能重复：上游已把它移到 model_usable 之后。
        self.assertNotIn("elif acct.cool_until > now:", out5)

    def test_dispatch_conflict_keeps_rotation_accounts_clone(self):
        ours = (
            "\tk.RotationAccounts = slices.Clone(k.RotationAccounts)\n"
            "\t// Keep only the release identity alive, not the config or client input.\n"
        )
        theirs = (
            "\t// Keep only the release identity and session key alive, not the client input.\n"
            "\t// Bind only on confirmed upstream 2xx and demote only on account-fault statuses.\n"
        )
        out = S.resolve_conflict_text(
            "gateway/internal/dispatch/dispatch.go", conflict(ours, theirs), "2.8.8"
        )
        self.assertTrue(out.startswith("\tk.RotationAccounts = slices.Clone(k.RotationAccounts)\n"))
        self.assertIn("session key", out)
        self.assertNotIn("release identity alive", out)
        self.assertNotIn("<<<<<<<", out)

    def test_wb_accounts_v290_pick_conflict_defers_rotation_to_ensure(self):
        ours = (
            "    def pick(self, realm=None, exclude=None, model=None, page=None, allowed=None,\n"
            "             scope=None):\n"
            + S.WB_ACCOUNTS_ROTATION_PICK_BLOCK
            + "        if page is not None:\n"
            "            snapshot = self._page_slice(snapshot, page)\n"
        )
        theirs = "    def _pick_from(self, snapshot, exclude, model, page=None):\n"
        out = S.resolve_conflict_text(
            "backend/wb_accounts.py", conflict(ours, theirs, "v2.9.0"), "2.9.0"
        )
        # 冲突块先采用上游 _pick_from 定义；本地轮播块由 ensure 重放进上游新 pick()。
        self.assertEqual(out, theirs)

    def test_wb_accounts_v292_remove_keeps_device_token_cleanup_and_rotation(self):
        ours = (
            "        try:\n"
            "            wb_settings.remove_account_from_rotation_keys(self.dir, uid)\n"
            "        except Exception as exc:\n"
            '            self.log("rotation list sync on remove failed for %s: %s"\n'
            '                     % (str(uid or "")[:8], exc))\n'
            "        return True\n"
        )
        theirs = (
            '            if getattr(self, "dir", ""):\n'
            "                try:\n"
            "                    clear_pushed_device_token(self.dir, uid=uid)\n"
            "                except Exception:\n"
            "                    pass\n"
            "            return True\n"
        )
        out = S.resolve_conflict_text(
            "backend/wb_accounts.py", conflict(ours, theirs, "v2.9.2"), "2.9.2"
        )
        self.assertIn("clear_pushed_device_token(self.dir, uid=uid)", out)
        self.assertIn("remove_account_from_rotation_keys(self.dir, uid)", out)
        self.assertEqual(out.count("return True"), 1)
        self.assertLess(out.index("clear_pushed_device_token"),
                        out.index("remove_account_from_rotation_keys"))
        compile(
            "class Pool:\n"
            "    def remove(self, uid):\n"
            "        with _account_path_lock(self.dir, uid):\n" + out,
            "<merged>",
            "exec",
        )

    def test_dashboard_conflict_v288_keeps_early_margin_and_settings_refresh(self):
        ours1 = (
            "    await postJSON('/settings/save', {\n"
            "      model_fallback: {enabled, auto_chain, chains},\n"
            "      free_cap_early_margin_m: earlyMargin,\n"
            "    });\n"
            "    toast(enabled ? '已保存并启用模型 6004 降级链' : '已保存模型降级链配置（当前未启用）', 'ok');\n"
        )
        theirs1 = (
            "    const r = await postJSON('/settings/save', {model_fallback: {enabled, auto_chain, chains}});\n"
            "    if(r && r.policy_pending === true) toast('已保存，等待 Go 同步', 'warn');\n"
            "    else toast(enabled ? '已保存并启用模型 6004 降级链' : '已保存模型降级链配置（当前未启用）', 'ok');\n"
        )
        out1 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours1, theirs1), "2.8.8"
        )
        self.assertIn("    const r = await postJSON('/settings/save', {\n", out1)
        self.assertIn("      free_cap_early_margin_m: earlyMargin,\n", out1)
        self.assertIn("policy_pending", out1)
        self.assertEqual(out1.count("const r = await postJSON"), 1)
        self.assertNotIn("<<<<<<<", out1)

        ours2 = (
            "  // 账号新增/导入/删除会自动维护轮播列表；切回 Key 管理页时重拉一次\n"
            "  if(tab === 'api' && prevTab !== 'api' && PANEL_READY\n"
            "      && typeof loadSettings === 'function'){\n"
            "    try { loadSettings(false, {deferSecondary: true}); } catch(e){}\n"
            "  }\n"
            "  if(tab === 'gateway' && typeof initAcctColResize === 'function'){\n"
            "    var runModelResize = function(){ initAcctColResize('models'); };\n"
        )
        theirs2 = (
            "  if(tab === 'gateway'){\n"
            "    if(PANEL_READY && _modelsLoadedRealm !== window.VIEW_REALM && typeof loadModels === 'function'){\n"
            "      loadModels();\n"
            "    }\n"
            "    if(typeof initAcctColResize === 'function'){\n"
            "      var runModelResize = function(){ initAcctColResize('models'); };\n"
            "    }\n"
        )
        out2 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours2, theirs2), "2.8.8"
        )
        self.assertIn("loadSettings(false, {deferSecondary: true})", out2)
        self.assertIn("_modelsLoadedRealm", out2)
        self.assertIn("if(tab === 'api'", out2)
        self.assertLess(out2.index("if(tab === 'api'"),
                        out2.index("if(tab === 'gateway'){"))
        self.assertNotIn("tab === 'gateway' && typeof initAcctColResize", out2)
        self.assertNotIn("<<<<<<<", out2)

    def test_dashboard_conflict_v290_keeps_outlet_markers_and_intl_stagger(self):
        ours1 = (
            '  <section id="sectionDailyTasks" data-task-outlet-block="intl cn" style="margin-bottom:24px">\n'
            '    <div class="tw-section-head">\n'
            '    <div class="tw-separator" data-task-outlet-block="intl">\n'
            '      <div class="tw-section-head">\n'
        )
        theirs1 = (
            '  <section id="sectionDailyTasks" style="margin-bottom:24px">\n'
            '    <div class="dt-card dt-card-master">\n'
            '      <div class="dt-head">\n'
            '    <div class="dt-card dt-card-intl">\n'
            '      <div class="dt-head">\n'
        )
        out1 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours1, theirs1, "v2.9.0"), "2.9.0"
        )
        self.assertIn('class="dt-card dt-card-master"', out1)
        self.assertIn('<div class="dt-card dt-card-intl" data-task-outlet-block="intl">', out1)
        self.assertIn('data-task-outlet-block="intl cn"', out1)
        self.assertNotIn("tw-separator", out1)

        ours2 = (
            '      <div class="tw-form-actions tw-mb-3">\n'
            '        <input type="number" id="setIntlCheckinDelayMin" min="0" max="300">\n'
            '        <input type="number" id="setIntlCheckinJitterMinutes" min="0" max="59">\n'
            '        <button class="sec" onclick="saveIntlCheckinStagger(this)">保存签到节奏</button>\n'
            "      </div>\n"
        )
        theirs2 = (
            '      <div class="dt-intl-grid">\n'
            '        <div class="dt-subbox">\n'
            '          <div class="tw-help" style="margin:0">默认开启。调度器在签到时段自动领取，关闭后仍可手动补签。</div>\n'
            "        </div>\n"
            "      </div>\n"
        )
        out2 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours2, theirs2, "v2.9.0"), "2.9.0"
        )
        self.assertIn('class="dt-intl-grid"', out2)
        self.assertIn('id="setIntlCheckinDelayMin"', out2)
        self.assertIn('id="setIntlCheckinJitterMinutes"', out2)
        self.assertIn("saveIntlCheckinStagger(this)", out2)
        self.assertLess(out2.index("关闭后仍可手动补签"), out2.index("setIntlCheckinDelayMin"))
        self.assertNotIn("tw-mb-3", out2)

        ours3 = (
            '    <div class="tw-separator tw-mt-4" data-task-outlet-block="cn">\n'
            '      <div class="tw-section-head">\n'
        )
        theirs3 = (
            '    <div class="dt-card dt-card-cn">\n'
            '      <div class="dt-head">\n'
        )
        out3 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours3, theirs3, "v2.9.0"), "2.9.0"
        )
        self.assertIn('<div class="dt-card dt-card-cn" data-task-outlet-block="cn">', out3)

        ours4 = (
            "      ? ' <span class=\"badge mini\" style=\"font-size:10px;font-weight:600\">'"
            " + esc(realmShortLabel(m.realm)) + '</span>'\n"
        )
        theirs4 = (
            "      ? ' <span class=\"badge mini model-realm-tag\" style=\"font-size:10px;font-weight:600\">'"
            " + esc(realmTagMap[m.realm] || m.realm) + '</span>'\n"
            "      : '';\n"
            "    const realmBadgeMobile = (window.VIEW_REALM === 'all' && m.realm)\n"
            "      ? ' <span class=\"badge mini model-realm-mobile\" style=\"font-size:10px;font-weight:600\">'"
            " + esc(realmTagMap[m.realm] || m.realm) + '</span>'\n"
            "      : '';\n"
        )
        out4 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours4, theirs4, "v2.9.0"), "2.9.0"
        )
        self.assertEqual(out4.count("esc(realmShortLabel(m.realm))"), 2)
        self.assertIn("realmBadgeMobile", out4)
        self.assertIn("model-realm-mobile", out4)
        self.assertNotIn("realmTagMap", out4)

        ours5 = '    "轮播模式": "輪播模式",\n'
        theirs5 = '    "新登预热后置": "新登預熱後置"\n'
        out5 = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours5, theirs5, "v2.9.0"), "2.9.0"
        )
        self.assertIn("轮播模式", out5)
        self.assertIn("新登预热后置", out5)
        self.assertIn('"新登預熱後置",\n', out5)

    def test_new_conflict_rules_are_registered(self):
        for path in (
            "backend/wb_accounts.py",
            "backend/wb_codearts.py",
            "backend/wb_management_accounts.py",
            "backend/wb_management_pool.py",
            "frontend/dashboard.html",
            "gateway/cmd/wb-gateway/catalog_metadata.go",
            "gateway/internal/dispatch/dispatch.go",
            "tests/_test_checkin_state.py",
        ):
            self.assertIn(path, S.CONFLICT_RULES)
            self.assertIn(path, S.CONFLICT_MERGERS)
        S.check_conflict_paths(["backend/wb_accounts.py", "backend/wb_codearts.py",
                                "backend/wb_management_accounts.py",
                                "backend/wb_management_pool.py",
                                "frontend/dashboard.html",
                                "gateway/cmd/wb-gateway/catalog_metadata.go",
                                "gateway/internal/dispatch/dispatch.go",
                                "tests/_test_checkin_state.py"])

    def test_checkin_state_conflict_keeps_local_dynamic_today(self):
        text = conflict(
            '                "updated_iso": today + " 00:10:00",\n'
            '                "checkin": {"today_checked_in": False, "today_credit": 25},\n'
            "            }\n"
            '            account.last_checkin = today + " 09:00:00"\n',
            '                "updated_iso": f"{today} 00:10:00",\n'
            '                "checkin": {"today_checked_in": False, "today_credit": 25},\n'
            "            }\n"
            '            account.last_checkin = f"{today} 09:00:00"\n',
            "v2.9.2",
        )
        out = S.resolve_conflict_text(
            "tests/_test_checkin_state.py", text, "2.9.2"
        )
        self.assertIn('today + " 00:10:00"', out)
        self.assertIn('today + " 09:00:00"', out)
        self.assertNotIn("<<<<<<<", out)
        with self.assertRaises(SystemExit):
            S.resolve_conflict_text(
                "tests/_test_checkin_state.py",
                conflict("x = 1\n", "y = 2\n", "v2.9.2"),
                "2.9.2",
            )

    def test_dashboard_v292_expiring_subpanel_keeps_rotation_sentence(self):
        sentence = (
            "轮播模式的 API Key 也生效，但只在其轮播名单内优先，"
            "今日候选耗尽或不可用时回到名单原顺序。"
        )
        ours = (
            '                <div class="tw-meta tw-mt-0.5">\n'
            "                  开启后，存在今日到期的有效积分包时，按到期时间从早到晚集中消耗"
            "（跳过会话粘滞与保留余额门槛，保留冷却/并发/日限额保护）；"
            "今日临期池耗尽或不可用时自动回退正常路由。" + sentence + "默认关闭。\n"
            "                </div>\n"
        )
        theirs = (
            '                <div class="settings-subpanel">\n'
            '                  <div class="settings-subpanel-row">\n'
            '                    <div class="tw-meta">\n'
            "                      开启后，存在今日到期的有效积分包时，按到期时间从早到晚集中消耗"
            "（跳过会话粘滞与保留余额门槛，保留冷却/并发/日限额保护）；"
            "今日临期池耗尽或不可用时自动回退正常路由。默认关闭。\n"
            "                    </div>\n"
            "                  </div>\n"
            "                </div>\n"
        )
        out = S.resolve_conflict_text(
            "frontend/dashboard.html", conflict(ours, theirs, "v2.9.2"), "2.9.2"
        )
        self.assertIn("settings-subpanel", out)
        self.assertIn(sentence + "默认关闭。", out)
        self.assertEqual(out.count("默认关闭。"), 1)
        self.assertNotIn("<<<<<<<", out)

    def test_wb_updates_conflict_restores_four_part_version_regex(self):
        theirs = (
            'VERSION_RE = re.compile(r"^v?(\\d+)\\.(\\d+)\\.(\\d+)$")\n'
            "# SemVer 2.0 build metadata\n"
        )
        out = S.resolve_conflict_text(
            "backend/wb_updates.py", conflict("", theirs, "v2.9.2"), "2.9.2"
        )
        self.assertIn(
            'VERSION_RE = re.compile(r"^v?(\\d+)\\.(\\d+)\\.(\\d+)(?:\\.(\\d+))?$")',
            out,
        )
        self.assertIn("SemVer 2.0 build metadata", out)
        self.assertNotIn("<<<<<<<", out)

    def test_dashboard_v292_worker_layout_uses_upstream_settings_classes(self):
        cases = [
            (
                '<div class="tw-section-head worker-mode-head">\n',
                '<div class="tw-section-head settings-section-divider">\n',
            ),
            (
                '          <div class="worker-custom-row">\n',
                '          <div class="settings-worker-custom">\n',
            ),
            (
                '        <div id="workerMonitor" hidden>\n',
                '        <div id="workerMonitor" class="settings-worker-monitor" hidden>\n',
            ),
        ]
        for ours, theirs in cases:
            out = S.resolve_conflict_text(
                "frontend/dashboard.html", conflict(ours, theirs, "v2.9.2"), "2.9.2"
            )
            self.assertEqual(out, theirs)
            self.assertNotIn("<<<<<<<", out)

    def test_management_accounts_conflict_keeps_local_registry_and_upstream_raccoon_import(self):
        text = conflict(
            "import wb_realm_registry\n",
            "import wb_raccoon\n",
            "v2.9.0",
        )
        out = S.resolve_conflict_text("backend/wb_management_accounts.py", text, "2.9.0")
        self.assertIn("import wb_realm_registry\n", out)
        self.assertIn("import wb_raccoon\n", out)
        self.assertNotIn("<<<<<<<", out)
        self.assertEqual(
            out,
            "import wb_raccoon\nimport wb_realm_registry\n",
        )
        with self.assertRaises(SystemExit):
            S.resolve_conflict_text(
                "backend/wb_management_accounts.py",
                conflict("x = 1\n", "y = 2\n", "v2.9.0"),
                "2.9.0",
            )

    def test_management_pool_conflict_keeps_raccoon_and_quwork_slot_counts(self):
        text = (
            "    try:\n"
            "<<<<<<< HEAD\n"
            "        for account in wb_quwork.pool_for(\n"
            "                app.ACCOUNTS_DIR, trigger_auto=False).accounts:\n"
            "=======\n"
            "        for account in wb_raccoon.pool_for(app.ACCOUNTS_DIR, trigger_auto=False).accounts:\n"
            ">>>>>>> v2.9.0\n"
            "            slot_id = account.proxy_slot\n"
            "            if slot_id and not account.disabled:\n"
            "                counts[slot_id] = counts.get(slot_id, 0) + 1\n"
            "    except Exception:\n"
            "<<<<<<< HEAD\n"
            "        # QuWork is optional too; never let its account file break the panel.\n"
            "=======\n"
            ">>>>>>> v2.9.0\n"
            "        pass\n"
            "    out = []\n"
        )
        out = S.resolve_conflict_text("backend/wb_management_pool.py", text, "2.9.0")
        self.assertIn("for account in wb_raccoon.pool_for(", out)
        self.assertIn("for account in wb_quwork.pool_for(", out)
        self.assertEqual(out.count("except Exception:"), 2)
        self.assertIn("QuWork is optional too", out)
        self.assertNotIn("<<<<<<<", out)
        # 合并后的代码必须仍是合法 Python：两个 try/except 各自闭合，共享正文
        # 归到 QuWork 的 for 循环上。
        compile("def f():\n" + out, "<merged>", "exec")
        self.assertLess(out.index("wb_raccoon.pool_for("),
                        out.index("wb_quwork.pool_for("))
        with self.assertRaises(SystemExit):
            S.resolve_conflict_text(
                "backend/wb_management_pool.py",
                conflict("x = 1\n", "y = 2\n", "v2.9.0"),
                "2.9.0",
            )

    def test_scheduler_conflict_keeps_realm_pause_and_prepare_refresh(self):
        ours = (
            "                        acct_touched = _pause_if_needed(acct_touched, acc.realm)\n"
            "                        if acc.refresh():\n"
        )
        theirs = (
            "                        acct_touched = _pause_if_needed(acct_touched)\n"
            "                        if renew():\n"
        )
        out = S.resolve_conflict_text(
            "backend/wb_scheduler.py", conflict(ours, theirs, "v2.9.4"), "2.9.4"
        )
        self.assertIn("_pause_if_needed(acct_touched, acc.realm)", out)
        self.assertIn("if renew():", out)
        self.assertNotIn("if acc.refresh():", out)
        self.assertNotIn("<<<<<<<", out)
        with self.assertRaises(SystemExit):
            S.resolve_conflict_text(
                "backend/wb_scheduler.py",
                conflict("x = 1\n", "y = 2\n", "v2.9.4"),
                "2.9.4",
            )

    def test_disk_providers_chat_conflict_keeps_switch_and_codearts_default_concurrency(self):
        ours = '\tswitch realm {\n\tcase "codearts":\n'
        theirs = '\tif realm == "codearts" {\n\t\tc.maxConcurrent = 1\n'
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/disk_providers_chat.go",
            conflict(ours, theirs, "v2.9.4"),
            "2.9.4",
        )
        self.assertIn('\tswitch realm {\n\tcase "codearts":\n\t\tc.maxConcurrent = 1\n', out)
        self.assertNotIn('if realm == "codearts"', out)
        self.assertNotIn("<<<<<<<", out)

    def test_disk_settings_schedule_conflict_keeps_comment_and_cst_names(self):
        comment = (
            "\t// WorkBuddy 的 expire_time 不带时区时按 UTC+8 解析（见下面的\n"
            "\t// ParseInLocation），所以“今日”也必须固定用北京时间日界。\n"
        )
        ours = (
            comment
            + '\tbeijing := time.FixedZone("UTC+8", 8*3600)\n'
            "\tnowBeijing := now.In(beijing)\n"
            "\tendOfToday := time.Date(nowBeijing.Year(), nowBeijing.Month(), nowBeijing.Day(), 23, 59, 59, 0, beijing)\n"
        )
        theirs = (
            '\tcst := time.FixedZone("CST", 8*3600)\n'
            "\tnowCST := now.In(cst)\n"
            "\tendOfToday := time.Date(nowCST.Year(), nowCST.Month(), nowCST.Day(), 23, 59, 59, 0, cst)\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/disk_settings_schedule.go",
            conflict(ours, theirs, "v2.9.4"),
            "2.9.4",
        )
        self.assertIn("固定用北京时间日界", out)
        self.assertIn('cst := time.FixedZone("CST", 8*3600)', out)
        self.assertNotIn("beijing :=", out)
        self.assertNotIn("nowBeijing", out)
        self.assertNotIn("<<<<<<<", out)

    def test_gateway_routing_conflict_keeps_unlisted_default_and_quwork(self):
        ours = (
            "\t\torder := slices.Clone(p.RealmPriority)\n"
            '\t\torder = append(order, p.Default, "cn", "intl", "codearts", "raccoon", "quwork")\n'
            "\t\tfor _, realm := range order {\n"
            "\t\t\tif supported[realm] {\n"
            "\t\t\t\tprimary = realm\n"
            "\t\t\t\tbreak\n"
        )
        theirs = (
            "\t\tif unlisted && supported[p.Default] {\n"
            "\t\t\tprimary = p.Default\n"
            "\t\t} else {\n"
            "\t\t\torder := slices.Clone(p.RealmPriority)\n"
            '\t\t\torder = append(order, p.Default, "cn", "intl", "codearts", "raccoon")\n'
            "\t\t\tfor _, realm := range order {\n"
            "\t\t\t\tif supported[realm] {\n"
            "\t\t\t\t\tprimary = realm\n"
            "\t\t\t\t\tbreak\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/routing.go",
            conflict(ours, theirs, "v2.9.4"),
            "2.9.4",
        )
        self.assertIn("if unlisted && supported[p.Default]", out)
        self.assertIn('"codearts", "raccoon", "quwork")', out)
        self.assertEqual(out.count("quwork"), 1)
        self.assertNotIn("<<<<<<<", out)

    def test_dispatch_routing_conflict_keeps_key_allowsmodel_and_serves_unlisted(self):
        ours = (
            "// AllowsModel 判断 Key 的模型限制是否允许 model；空列表表示不限制。\n"
            "func (k Key) AllowsModel(model string) bool {\n"
            "\treturn allows(k.Models, strings.ToLower(model))\n"
            "}\n"
            "\n"
            "// AllowsModel 对齐 dispatch 对账号的空列表即不限制规则。Key.Serves 刻意要求\n"
            "// 账号模型列表非空，因此配额降级的可用性检查使用这个更宽松的账号侧判断。\n"
            "func (a Account) AllowsModel(model string) bool {\n"
            "\treturn len(a.Models) == 0 || allows(a.Models, strings.ToLower(model))\n"
        )
        theirs = (
            "// ServesUnlisted reports whether an account with AllowUnlistedChat can serve\n"
            "// a model absent from every realm's catalog while still enforcing key and\n"
            "// per-account restrictions.\n"
            "func (k Key) ServesUnlisted(a Account, model string, clientNames ...string) bool {\n"
            "\tmodel = strings.ToLower(strings.TrimSpace(model))\n"
            "\tif !a.Enabled || !a.AllowUnlistedChat || (a.Expires > 0 && a.Expires <= time.Now().Unix()) ||\n"
            "\t\tlen(k.Accounts) > 0 && !slices.Contains(k.Accounts, a.UID) ||\n"
            "\t\t!a.AllowsModel(model) {\n"
            "\t\treturn false\n"
            "\t}\n"
            "\tif allows(k.Models, model) {\n"
            "\t\treturn true\n"
            "\t}\n"
            "\treturn false\n"
        )
        text = conflict(ours, theirs, "v2.9.4") + "}\n"
        out = S.resolve_conflict_text(
            "gateway/internal/dispatch/routing.go", text, "2.9.4"
        )
        self.assertIn("func (k Key) AllowsModel(model string) bool", out)
        self.assertIn("func (k Key) ServesUnlisted(", out)
        self.assertNotIn("func (a Account) AllowsModel", out)
        self.assertIn("!k.AllowsAccount(a.UID)", out)
        self.assertNotIn("slices.Contains", out)
        self.assertEqual(out.count("{"), out.count("}"))

    def test_portable_conflict_keeps_local_and_upstream_modules(self):
        ours = "wb_account_probe.py\nwb_checkin_schedule.py\n"
        theirs = "wb_device_token_feeder.py\n"
        out = S.resolve_conflict_text(
            "release/portable.txt", conflict(ours, theirs, "v2.9.4"), "2.9.4"
        )
        self.assertEqual(
            out,
            "wb_account_probe.py\nwb_checkin_schedule.py\nwb_device_token_feeder.py\n",
        )

    def test_deep_engine_v294_conflict_adds_model_filter_fields(self):
        ours = (
            "\tDefault     string            `json:\"default_realm\"`\n"
            "\tAliases     map[string]string `json:\"aliases\"`\n"
            "\tAgentModels []string          `json:\"agent_models,omitempty\"`\n"
            "\tPrompt      string            `json:\"prompt\"`\n"
        )
        theirs = (
            "\tDefault             string                       `json:\"default_realm\"`\n"
            "\tAliases             map[string]string            `json:\"aliases\"`\n"
            "\tAgentModels         []string                     `json:\"agent_models,omitempty\"`\n"
            "\tModelsOnlyAvailable bool                         `json:\"models_only_available,omitempty\"`\n"
            "\tFilterModelsByKey   *bool                        `json:\"filter_models_by_key,omitempty\"`\n"
            "\tExposedModels       map[string][]string          `json:\"exposed_models,omitempty\"`\n"
            "\tPrompt              string                       `json:\"prompt\"`\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(ours, theirs, "v2.9.4"),
            "2.9.4",
        )
        self.assertIn("ModelsOnlyAvailable", out)
        self.assertIn("FilterModelsByKey", out)
        self.assertIn("ExposedModels", out)
        self.assertLess(out.index("AgentModels"), out.index("ModelsOnlyAvailable"))
        self.assertLess(out.index("ModelsOnlyAvailable"), out.index("Prompt"))
        self.assertEqual(out.count("Default"), 1)
        self.assertEqual(out.count("Prompt"), 1)
        line = [ln for ln in out.splitlines() if "ModelsOnlyAvailable" in ln][0]
        self.assertEqual(
            line.split(),
            ["ModelsOnlyAvailable", "bool", '`json:"models_only_available,omitempty"`'],
        )

    def test_deep_engine_v294_lookup_conflict_uses_local_route_requested(self):
        ours = (
            "\t\t\tcandidates = routeCandidates(p, cfg, secret, routeRequested, realm)\n"
            "\t\t\tfor candidateIndex < len(candidates) && d.blocked.Load() && !isFreeModelPolicyRealm(p, routeModel(p, routeRequested, candidates[candidateIndex]), candidates[candidateIndex]) {\n"
        )
        theirs = (
            "\t\t\tcandidates = routeCandidates(p, cfg, secret, lookupModel, realm)\n"
            "\t\t\tfor candidateIndex < len(candidates) && d.blocked.Load() && !isFreeModelPolicyRealm(p, routeModel(p, lookupModel, candidates[candidateIndex]), candidates[candidateIndex]) {\n"
        )
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(ours, theirs, "v2.9.4"),
            "2.9.4",
        )
        self.assertEqual(out, ours)
        out2 = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(
                "\t\t\tmodel = routeModel(p, routeRequested, realm)\n",
                "\t\t\tmodel = routeModel(p, lookupModel, realm)\n",
                "v2.9.4",
            ),
            "2.9.4",
        )
        self.assertEqual(out2, "\t\t\tmodel = routeModel(p, routeRequested, realm)\n")

    def test_deep_engine_v294_keeps_both_6004_and_429_fallback_blocks(self):
        ours = (
            "\t\tif saw6004 && !blocked && written.status == 0 && len(usage) == 0 && fallbackHops < maxModelFallbackHops {\n"
            "\t\t\tnext := d.pickFallbackModel(p, lease.Key, cfg.Accounts, a.Realm, model, requested, fallbackHops, visitedModels)\n"
            '\t\t\tif next != "" {\n'
            "\t\t\t\tcontinue\n"
            "\t\t\tsaw6004 = false\n"
        )
        theirs = (
            "\t\tif chat && !provider && status == 429 && p.ModelFallback.Enabled && written.status == 0 && len(usage) == 0 && r.Context().Err() == nil {\n"
            "\t\t\tif fallbackModels == nil {\n"
            "\t\t\t\tfor _, cand := range resolveModelFallbackCandidates(p, a.Realm, initialModel, cfg.Accounts) {\n"
            "\t\t\t\t\tfallbackModels = append(fallbackModels, cand)\n"
            "\t\t\t\t}\n"
            "\t\t\t}\n"
            "\t\t\tif fallbackIdx < len(fallbackModels) {\n"
            "\t\t\t\tnextModel := fallbackModels[fallbackIdx]\n"
            "\t\t\t\tfallbackActive = true\n"
            "\t\t\t\tinitialModel = nextModel\n"
            "\t\t\t\tlease = nil\n"
        )
        text = conflict(ours, theirs, "v2.9.4") + "\t\t\t\tcontinue\n\t\t\t}\n\t\t}\n"
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go", text, "2.9.4"
        )
        self.assertIn("if saw6004 && !blocked", out)
        self.assertIn("if chat && !provider && status == 429", out)
        self.assertNotIn("fallbackActive", out)
        self.assertIn("routeRequested = nextModel", out)
        self.assertIn("visitedModels[strings.ToLower(nextModel)] = true", out)
        self.assertIn("fallbackFrom = initialModel", out)
        self.assertRegex(
            out,
            r"saw6004 = false\n\t\t\t\tcontinue\n\t\t\t}\n\t\t}\n\t\tif chat",
        )
        self.assertEqual(out.count("{"), out.count("}"))

    def test_deep_engine_v294_deeprow_keeps_fallback_and_iso(self):
        ours = (
            '\trow := deepRow(rid, lease, model, requested, kind, outcome, status, usage, start, first, streaming, len(input.Exclude) > 0 || fallbackFrom != "", effort, providerDone)\n'
            '\tif fallbackFrom != "" {\n'
            '\t\trow["fallback_from"] = fallbackFrom\n'
        )
        theirs = (
            '\trow := deepRow(rid, lease, model, requested, kind, outcome, status, usage, start, first, streaming, len(input.Exclude) > 0, effort, providerDone)\n'
            "\tif p != nil && p.zone != nil {\n"
            '\t\trow["iso"] = time.UnixMilli(int64(row["at"].(float64) * 1000)).In(p.zone).Format("2006-01-02T15:04:05")\n'
        )
        text = conflict(ours, theirs, "v2.9.4") + "\t}\n"
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go", text, "2.9.4"
        )
        self.assertIn('len(input.Exclude) > 0 || fallbackFrom != ""', out)
        self.assertIn('row["fallback_from"] = fallbackFrom', out)
        self.assertIn('row["iso"] =', out)
        self.assertEqual(out.count("row := deepRow("), 1)
        self.assertEqual(out.count("{"), out.count("}"))

    def test_v296_conflict_rules_are_registered(self):
        paths = [
            "backend/wb_classic_upstream.py",
            "backend/wb_management_settings.py",
            "backend/wb_raccoon.py",
            "backend/wb_realm_fallback.py",
            "backend/wb_settings.py",
        ]
        for path in paths:
            self.assertIn(path, S.CONFLICT_RULES)
            self.assertIn(path, S.CONFLICT_MERGERS)
        S.check_conflict_paths(paths)

    def test_wb_classic_upstream_v296_keeps_early_margin_and_fallback_guard(self):
        ours = (
            '    fb_enabled = bool(fb_cfg.get("enabled"))\n'
            "    try:\n"
            "        early_margin_m = int(\n"
            "            wb_settings.free_cap_early_margin_m(app.ACCOUNTS_DIR) or 0)\n"
            "    except Exception:\n"
            "        early_margin_m = 0\n"
        )
        theirs = (
            "    # routing control center may drive the model chain itself\n"
            '    fb_enabled = bool(fb_cfg.get("enabled")) and allow_model_fallback\n'
        )
        out = S.resolve_conflict_text(
            "backend/wb_classic_upstream.py",
            conflict(ours, theirs, "v2.9.6"),
            "2.9.6",
        )
        self.assertIn("allow_model_fallback", out)
        self.assertIn("free_cap_early_margin_m", out)
        self.assertEqual(out.count("fb_enabled ="), 1)
        self.assertLess(out.index("allow_model_fallback"),
                        out.index("free_cap_early_margin_m"))
        self.assertNotIn("<<<<<<<", out)

    def test_wb_management_settings_v296_keeps_quwork_early_margin_and_routing(self):
        imports = S.resolve_conflict_text(
            "backend/wb_management_settings.py",
            conflict("import wb_quwork\n", "import wb_routing_order\n", "v2.9.6"),
            "2.9.6",
        )
        self.assertIn("import wb_quwork\n", imports)
        self.assertIn("import wb_routing_order\n", imports)

        panel_ours = (
            '        "free_cap_early_margin_m": wb_settings.free_cap_early_margin_m(\n'
            "            app.ACCOUNTS_DIR),\n"
        )
        panel_theirs = (
            '        "routing": wb_settings.routing_config(app.ACCOUNTS_DIR),\n'
            '        "routing_stages": wb_routing_order.stages_view(\n'
            "            wb_settings.routing_config(app.ACCOUNTS_DIR)),\n"
        )
        panel = S.resolve_conflict_text(
            "backend/wb_management_settings.py",
            conflict(panel_ours, panel_theirs, "v2.9.6"),
            "2.9.6",
        )
        self.assertIn('"free_cap_early_margin_m"', panel)
        self.assertIn('"routing":', panel)
        self.assertIn('"routing_stages":', panel)

        save = S.resolve_conflict_text(
            "backend/wb_management_settings.py",
            conflict(
                '    if "free_cap_early_margin_m" in payload:\n        pass\n',
                '    if "routing" in payload:\n        pass\n',
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn('if "free_cap_early_margin_m" in payload:', save)
        self.assertIn('if "routing" in payload:', save)
        self.assertNotIn("<<<<<<<", save)

    def test_wb_raccoon_v296_keeps_rotation_slow_mode_and_model_guard(self):
        ours = (
            '        rotation = getattr(allowed_accounts, "rotation_order", None)\n'
            "        if rotation is not None:\n"
            "            order = {uid: index for index, uid in enumerate(rotation)}\n"
            "            candidates = [\n"
            "                a for a in accounts\n"
            "                if a.uid not in exclude\n"
            "                and (allowed_accounts is None or a.uid in allowed_accounts)\n"
            "                and a.healthy(now)\n"
            "                and a.active_concurrent < a.max_concurrent\n"
            "                and a.model_usable(model, now)\n"
            "                and not a.model_guard_blocked(model)\n"
            "            ]\n"
            "            capable = [a for a in candidates if a.has_model(model)]\n"
            "            pool = capable or candidates\n"
            "            if not pool:\n"
            "                return None\n"
            "            pool.sort(key=lambda a: order.get(a.uid, len(order)))\n"
            "            return pool[0]\n"
        )
        theirs = (
            "            pinned_uid = self._slow_active_uid\n"
            '        if slow.get("active"):\n'
            "            def _usable(acct):\n"
            "                return (acct.uid not in exclude\n"
            "                        and (allowed_accounts is None or acct.uid in allowed_accounts)\n"
            "                        and acct.healthy(now)\n"
            "                        and acct.model_usable(model, now))\n"
            "            return None\n"
        )
        out = S.resolve_conflict_text(
            "backend/wb_raccoon.py",
            conflict(ours, theirs, "v2.9.6"),
            "2.9.6",
        )
        self.assertTrue(out.startswith("            pinned_uid = self._slow_active_uid\n"))
        self.assertIn("self._eff_max_concurrent(a, slow)", out)
        self.assertIn("slow.get(\"prefer_expiring\")", out)
        self.assertIn("self._slow_active_uid = chosen.uid", out)
        self.assertIn("not acct.model_guard_blocked(model)", out)
        self.assertLess(out.index("rotation_order"), out.index('if slow.get("active")'))
        compile(
            "def pick(self, model='', session_key=None, exclude=None, allowed_accounts=None):\n"
            "        with self._lock:\n"
            "            accounts = []\n"
            "            sticky_uid = None\n"
            + out
            + "        return None\n",
            "<merged-raccoon-pick>",
            "exec",
        )

        busy = S.resolve_conflict_text(
            "backend/wb_raccoon.py",
            conflict(
                "            and (model is None or not a.model_guard_blocked(model))\n"
                "            and a.active_concurrent >= a.max_concurrent\n",
                "            and a.active_concurrent >= self._eff_max_concurrent(a, slow)\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("not a.model_guard_blocked(model)", busy)
        self.assertIn("self._eff_max_concurrent(a, slow)", busy)
        self.assertNotIn("a.active_concurrent >= a.max_concurrent", busy)

    def test_wb_realm_fallback_v296_keeps_registry_and_quwork_with_model_chain(self):
        imports = S.resolve_conflict_text(
            "backend/wb_realm_fallback.py",
            conflict(
                "import wb_realm_registry\n",
                "import wb_model_fallback\nimport wb_routing_order\n\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertEqual(
            imports,
            "import wb_model_fallback\nimport wb_realm_registry\nimport wb_routing_order\n\n",
        )
        bodies = S.resolve_conflict_text(
            "backend/wb_realm_fallback.py",
            conflict(
                "def _open_quwork(payload, session_key, allowed):\n    return 'quwork'\n",
                "def _model_fallback_config():\n    return {}\n\n"
                "def _open_realm_first(payload):\n    return 'realm'\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("def _open_quwork", bodies)
        self.assertIn("def _open_realm_first", bodies)
        self.assertIn("def _model_fallback_config", bodies)
        self.assertLess(bodies.index("def _open_realm_first"),
                        bodies.index("def _open_quwork"))

    def test_wb_settings_v296_keeps_realm_registry_with_new_imports(self):
        out = S.resolve_conflict_text(
            "backend/wb_settings.py",
            conflict(
                "import wb_realm_registry\n",
                "import wb_proxy_api\nimport wb_routing_order\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertEqual(
            out,
            "import wb_proxy_api\nimport wb_realm_registry\nimport wb_routing_order\n",
        )

    def test_wb_codearts_v296_keeps_reserve_slow_mode_rotation_and_guard(self):
        methods = S.resolve_conflict_text(
            "backend/wb_codearts.py",
            conflict(
                "    def set_reserve_credits(self, uid, value):\n        return True\n",
                "    def slow_active_uid(self):\n        return ''\n\n"
                "    def _eff_max_concurrent(self, acct, slow=None):\n        return 1\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("def set_reserve_credits", methods)
        self.assertIn("def slow_active_uid", methods)
        self.assertIn("def _eff_max_concurrent", methods)

        ours = (
            '        rotation = getattr(allowed_accounts, "rotation_order", None)\n'
            "        if rotation is not None:\n"
            "            order = {uid: index for index, uid in enumerate(rotation)}\n"
            "            candidates = [\n"
            "                a for a in accounts\n"
            "                if a.uid not in exclude\n"
            "                and (allowed_accounts is None or a.uid in allowed_accounts)\n"
            "                and a.healthy(now) and a.active_concurrent < a.max_concurrent\n"
            "                and a.model_usable(model, now)\n"
            "                and not a.model_guard_blocked(model)\n"
            "            ]\n"
            "            capable = [a for a in candidates if a.has_model(model)]\n"
            "            pool = capable or candidates\n"
            "            if not pool:\n"
            "                return None\n"
            "            pool.sort(key=lambda a: order.get(a.uid, len(order)))\n"
            "            return pool[0]\n"
        )
        theirs = (
            "            pinned_uid = self._slow_active_uid\n"
            '        if slow.get("active"):\n'
            "            def _usable(acct):\n"
            "                return (acct.uid not in exclude\n"
            "                        and (allowed_accounts is None or acct.uid in allowed_accounts)\n"
            "                        and acct.healthy(now)\n"
            "                        and acct.model_usable(model, now))\n"
            "            return None\n"
        )
        picked = S.resolve_conflict_text(
            "backend/wb_codearts.py",
            conflict(ours, theirs, "v2.9.6"),
            "2.9.6",
        )
        self.assertTrue(picked.startswith("            pinned_uid = self._slow_active_uid\n"))
        self.assertIn("self._eff_max_concurrent(a, slow)", picked)
        self.assertIn("self._slow_active_uid = chosen.uid", picked)
        self.assertIn("not acct.model_guard_blocked(model)", picked)
        self.assertLess(picked.index("rotation_order"), picked.index('if slow.get("active")'))
        compile(
            "def pick(self, model='', session_key=None, exclude=None, allowed_accounts=None):\n"
            "        with self._lock:\n"
            "            accounts = []\n"
            "            sticky_uid = None\n"
            + picked
            + "        return None\n",
            "<merged-codearts-pick>",
            "exec",
        )

        busy = S.resolve_conflict_text(
            "backend/wb_codearts.py",
            conflict(
                "                and (model is None or not acct.model_guard_blocked(model))\n"
                "                and acct.active_concurrent >= acct.max_concurrent]\n",
                "                and acct.active_concurrent >= self._eff_max_concurrent(acct, slow)]\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("not acct.model_guard_blocked(model)", busy)
        self.assertIn("self._eff_max_concurrent(acct, slow)", busy)
        self.assertNotIn("acct.active_concurrent >= acct.max_concurrent", busy)

    def test_dashboard_v296_merges_styles_nav_settings_summary(self):
        styles = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                '<style id="overview-default-exit-layout">\n.a{}\n',
                '<style id="routingCenterStyles">\n#pageRouting{}\n',
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertEqual(styles.count("<style"), 2)
        self.assertEqual(styles.count("</style>"), 1)
        self.assertLess(styles.index("overview-default-exit-layout"),
                        styles.index("routingCenterStyles"))

        section = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                '      <section data-cat="models" data-settings-group="stability" '
                'data-setting-keywords="model_fallback 6004 降级链 限流映射 fallback 提前 余量 early margin">\n',
                '      <section data-cat="stability" data-settings-group="stability" '
                'data-setting-keywords="model_fallback 6004 降级链 限流映射 fallback">\n',
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn('data-cat="stability"', section)
        self.assertIn("提前 余量 early margin", section)
        self.assertNotIn('data-cat="models"', section)

        nav = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                "      overview: '总览', gateway: '网关', accounts: '账号', tasks: '自动化任务', analytics: '用量',\n"
                "      agents: '智能体', api: '接入', settings: '设置', logs: '日志'\n",
                "      gateway: '网关', accounts: '账号', tasks: '自动化任务', analytics: '用量',\n"
                "      agents: '智能体', api: '接入', media: '媒体', routing: '路由调度', settings: '设置', logs: '日志'\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("overview: '总览'", nav)
        self.assertIn("media: '媒体'", nav)
        self.assertIn("routing: '路由调度'", nav)

        head = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                "    navHead.innerHTML = '<span>设置导航</span><small id=\"nextSettingsCount\"></small>';\n",
                "    navHead.innerHTML = '<span>设置导航</span><small data-settings-summary data-no-i18n></small>';\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn('id="nextSettingsCount"', head)
        self.assertIn("data-settings-summary", head)

        counts = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                "    // 总数不再写死：设置项会增减，页面上方的小字必须跟着真实可见项数走。\n"
                "    var headCount = document.getElementById('nextSettingsCount');\n"
                "    if(headCount) setTextOnce(headCount, '7 个分组 · ' + total + ' 项');\n",
                "    var total = 0;\n"
                "    for(var gk in counts){ if(Object.prototype.hasOwnProperty.call(counts, gk)) total += counts[gk]; }\n"
                "    var summary = document.querySelector('.next-srail-head [data-settings-summary]');\n"
                "    if(summary){\n"
                "      setTextOnce(summary, lang === 'en' ? 'x' : 'y');\n"
                "    }\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("data-settings-summary", counts)
        self.assertIn("lang === 'en'", counts)
        self.assertIn("nextSettingsCount", counts)
        self.assertIn("'7 个分组 · ' + total + ' 项'", counts)
        self.assertIn("} else {", counts)
        self.assertNotIn("var total = 0;", counts)

    def test_deep_engine_v296_merges_revocation_slow_mode_and_6004_fallback(self):
        revoked = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(
                "\t\t\tvar coolErr *dispatch.CooldownError\n"
                "\t\t\tinitialUnavailable := !started\n"
                "\t\t\tif started && last != nil {\n",
                "\t\t\tvar revErr *errRevocationBreaker\n"
                "\t\t\tif errors.As(err, &revErr) {\n"
                "\t\t\t\trevocationBreakerErr = revErr\n"
                "\t\t\t}\n"
                "\t\t\tif started {\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("revocationBreakerErr = revErr", revoked)
        self.assertIn("initialUnavailable", revoked)
        self.assertTrue(revoked.endswith("\t\t\tif started && last != nil {\n"))
        self.assertNotIn("\t\t\tif started {\n", revoked)

        slow = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(
                "\t\tvisitedModels[strings.ToLower(model)] = true\n"
                "\t\tif target := d.earlySwitchTarget(p); target != \"\" {\n",
                "\t\tif prev := prevSlow[a.Realm]; prev != \"\" {\n"
                "\t\t\tg.dropAccountIdle(prev)\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("dropAccountIdle(prev)", slow)
        self.assertIn("earlySwitchTarget", slow)
        self.assertLess(slow.index("dropAccountIdle(prev)"), slow.index("earlySwitchTarget"))
        self.assertIn("dropAccountIdle(prev)\n\t\t}\n\t\tvisitedModels", slow)

        breaker = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/deep_engine.go",
            conflict(
                "\t\tif saw6004 && !blocked && written.status == 0 {\n"
                "\t\t\tif next != \"\" {\n"
                "\t\t\t\tcontinue\n",
                "\t\tif trippedBreakerNow {\n"
                "\t\t\tif rem := d.revocationHoldRemaining(); rem > 0 {\n"
                "\t\t\t\tstatus = http.StatusServiceUnavailable\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("if trippedBreakerNow {", breaker)
        self.assertIn("if saw6004 && !blocked && !trippedBreakerNow &&", breaker)
        self.assertLess(breaker.index("if trippedBreakerNow"),
                        breaker.index("if saw6004"))
        self.assertEqual((breaker + "\t\t\t}\n\t\t}\n").count("{"), (breaker + "\t\t\t}\n\t\t}\n").count("}"))

    def test_dispatch_v296_merges_pick_signature_call_and_slow_rotation(self):
        signature = S.resolve_conflict_text(
            "gateway/internal/dispatch/dispatch.go",
            conflict(
                "func (p *Pool) pick(accounts []Account, in Input, id sessionID, limit int, now time.Time, available bool, rotation []string) (*Account, time.Duration, bool) {\n",
                "func (p *Pool) pick(accounts []Account, in Input, id sessionID, limit int, now time.Time, available bool, slow ...SlowModeConfig) (*Account, time.Duration, bool) {\n"
                "\tif len(slow) > 0 && slow[0].Active(in.Realm) {\n"
                "\t\treturn p.pickSlow(accounts, in, id, limit, now, available, slow[0])\n"
                "\t}\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("rotation []string, slow ...SlowModeConfig", signature)
        self.assertIn("slow[0].Active(in.Realm) && rotation == nil", signature)
        self.assertIn("return p.pickSlow", signature)

        call = S.resolve_conflict_text(
            "gateway/internal/dispatch/dispatch.go",
            conflict(
                "\t\t\tselected, wake, eligible := p.pick(accounts, in, id, cfg.AccountLimit, now, available, rotation)\n",
                "\t\t\tselected, wake, eligible := p.pick(accounts, in, id, cfg.AccountLimit, now, available, cfg.SlowMode)\n",
                "v2.9.6",
            ),
            "2.9.6",
        )
        self.assertIn("available, rotation, cfg.SlowMode)", call)
        self.assertNotIn("available, cfg.SlowMode)", call)

    def test_v297_conflict_rules_are_registered(self):
        paths = [
            "backend/wb_management_http.py",
            "gateway/cmd/wb-gateway/disk_settings_keys.go",
        ]
        for path in paths:
            self.assertIn(path, S.CONFLICT_RULES)
            self.assertIn(path, S.CONFLICT_MERGERS)
        S.check_conflict_paths(paths)

    def test_wb_management_http_v297_keeps_pool_scope_and_rotation_fields(self):
        out = S.resolve_conflict_text(
            "backend/wb_management_http.py",
            conflict(
                '                    "account_mode": account_mode,\n'
                '                    "rotation_accounts": rotation_accounts,\n',
                '                    "pool_scope": pool_scope,\n',
                "v2.9.7",
            ),
            "2.9.7",
        )
        self.assertIn('"pool_scope": pool_scope,', out)
        self.assertIn('"account_mode": account_mode,', out)
        self.assertIn('"rotation_accounts": rotation_accounts,', out)
        self.assertEqual(out.count('"pool_scope": pool_scope,'), 1)
        self.assertNotIn("<<<<<<<", out)
        with self.assertRaises(SystemExit):
            S.resolve_conflict_text(
                "backend/wb_management_http.py",
                conflict('                    "other": other,\n',
                         '                    "pool_scope": pool_scope,\n', "v2.9.7"),
                "2.9.7",
            )

    def test_disk_settings_keys_v297_keeps_pool_scope_and_rotation_allowlist(self):
        out = S.resolve_conflict_text(
            "gateway/cmd/wb-gateway/disk_settings_keys.go",
            conflict(
                '\t\tcase "id", "name", "key", "realm", "models", "accounts", "concurrency_limit", "max_concurrency",\n'
                '\t\t\t"account_mode", "rotation_accounts", "daily_token_limit", "credit_limit", "enabled",\n'
                '\t\t\t"created_at", "deleted_at":\n',
                '\t\tcase "id", "name", "key", "realm", "pool_scope", "models", "accounts", "concurrency_limit", "max_concurrency",\n'
                '\t\t\t"daily_token_limit", "credit_limit", "enabled", "created_at", "deleted_at":\n',
                "v2.9.7",
            ),
            "2.9.7",
        )
        for field in ('"pool_scope"', '"account_mode"', '"rotation_accounts"',
                      '"created_at", "deleted_at":'):
            self.assertIn(field, out)
        self.assertEqual(out.count('"pool_scope"'), 1)
        self.assertNotIn("<<<<<<<", out)
        with self.assertRaises(SystemExit):
            S.resolve_conflict_text(
                "gateway/cmd/wb-gateway/disk_settings_keys.go",
                conflict('\t\tcase "other":\n', '\t\tcase "pool_scope":\n', "v2.9.7"),
                "2.9.7",
            )

    def test_wb_settings_v297_keeps_pool_scope_and_rotation_fields(self):
        cleaned = S.resolve_conflict_text(
            "backend/wb_settings.py",
            conflict(
                '        "account_mode": _clean_account_mode(entry.get("account_mode")),\n'
                '        "rotation_accounts": _clean_account_refs(entry.get("rotation_accounts")),\n',
                '        "pool_scope": clean_key_pool_scope(entry.get("pool_scope")),\n',
                "v2.9.7",
            ),
            "2.9.7",
        )
        self.assertIn('"pool_scope": clean_key_pool_scope(entry.get("pool_scope")),', cleaned)
        self.assertIn('"account_mode": _clean_account_mode(entry.get("account_mode")),', cleaned)
        self.assertIn('"rotation_accounts": _clean_account_refs(entry.get("rotation_accounts")),', cleaned)
        self.assertLess(cleaned.index('"pool_scope"'), cleaned.index('"account_mode"'))

        legacy = S.resolve_conflict_text(
            "backend/wb_settings.py",
            conflict(
                '                    "account_mode": "allow",\n'
                '                    "rotation_accounts": [],\n',
                '                    "pool_scope": "",\n',
                "v2.9.7",
            ),
            "2.9.7",
        )
        self.assertIn('"pool_scope": "",', legacy)
        self.assertIn('"account_mode": "allow",', legacy)
        self.assertIn('"rotation_accounts": [],', legacy)
        self.assertNotIn("<<<<<<<", legacy)

    def test_dispatch_v297_keeps_pool_scope_rotation_fields_and_allows_account(self):
        ours = (
            "\tID               string   `json:\"id\"`\n"
            "\tRealm            string   `json:\"realm\"`\n"
            "\tEnabled          bool     `json:\"enabled\"`\n"
            "\tAccountMode      string   `json:\"account_mode,omitempty\"`\n"
            "\tRotationAccounts []string `json:\"rotation_accounts,omitempty\"`\n"
            "}\n\n"
            "// AllowsAccount reports whether the key's account scope permits uid.\n"
            "func (k Key) AllowsAccount(uid string) bool {\n"
            "\treturn k.AccountMode == \"rotation\"\n"
            "}\n\n"
            "type Account struct {\n"
            "\tUID         string   `json:\"uid\"`\n"
            "\tRealm       string   `json:\"realm\"`\n"
            "\tModels      []string `json:\"models\"`\n"
        )
        theirs = (
            "\tID          string   `json:\"id\"`\n"
            "\tRealm       string   `json:\"realm\"`\n"
            "\tPoolScope   string   `json:\"pool_scope,omitempty\"`\n"
            "}\n\n"
            "type Account struct {\n"
            "\tUID         string   `json:\"uid\"`\n"
            "\tRealm       string   `json:\"realm\"`\n"
            "\tPoolScope   string   `json:\"pool_scope,omitempty\"`\n"
            "\tModels      []string `json:\"models\"`\n"
        )
        out = S.resolve_conflict_text(
            "gateway/internal/dispatch/dispatch.go",
            conflict(ours, theirs, "v2.9.7"),
            "2.9.7",
        )
        self.assertTrue(out.startswith("\tID               string"))
        self.assertEqual(out.count("type Account struct {"), 1)
        self.assertEqual(out.count('`json:"pool_scope,omitempty"`'), 2)
        self.assertIn("AccountMode", out)
        self.assertIn("RotationAccounts", out)
        self.assertIn("func (k Key) AllowsAccount", out)
        self.assertNotIn("<<<<<<<", out)

    def test_dashboard_v297_keeps_quwork_title_and_pool_scope_disabling(self):
        banner = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                "    el.title = '合并自当前已启用出口的模型目录：国际版 / 国内版 / 华为云（CodeArts）/ 小浣熊（Raccoon）/ QuWork，按模型 ID 去重。';\n"
                "    el.innerHTML = '<b>✓ 全部出口合并模型目录</b>'\n"
                "      + '<span style=\"color:var(--dim)\">当前共 ' + (Array.isArray(window.MODELS_DATA) ? window.MODELS_DATA.length : 0)\n",
                "    el.title = '合并自当前已启用出口的模型目录：国际版 / 国内版 / 华为云（CodeArts）/ 小浣熊（Raccoon），按模型 ID 去重。';\n"
                "    el.innerHTML = '<span style=\"white-space:nowrap;overflow:hidden;text-overflow:ellipsis\">✓ 全部出口合并模型目录 · 当前共 '\n"
                "      + (Array.isArray(window.MODELS_DATA) ? window.MODELS_DATA.length : 0)\n",
                "v2.9.7",
            ),
            "2.9.7",
        )
        self.assertIn("/ QuWork，按模型 ID 去重", banner)
        self.assertIn("✓ 全部出口合并模型目录 · 当前共", banner)
        self.assertNotIn("<b>✓ 全部出口合并模型目录</b>", banner)

        choices = S.resolve_conflict_text(
            "frontend/dashboard.html",
            conflict(
                "      const realmChoices = realmKeyChoices(row.realm);\n"
                "      const options = realmChoices.map(([val, lbl]) =>\n"
                "        '<option value=\"' + val + '\"' + ((row.realm || '') === val ? ' selected' : '') + '>' + lbl + '</option>'\n"
                "      ).join('');\n",
                "      let realmChoices = REALM_CHOICES.concat(\n"
                "        (window.REALM_OPTIONS || []).includes('codearts')\n"
                "          ? [['codearts', '固定 CodeArts 出口']] : []);\n"
                "      const scopeVal = row.pool_scope || '';\n"
                "      const options = realmChoices.map(([val, lbl]) => {\n"
                "        const disabledAttr = (scopeVal === 'media' && val !== '' && val !== 'cn' && val !== 'intl') ? ' disabled' : '';\n"
                "        return '<option value=\"' + val + '\"' + ((row.realm || '') === val ? ' selected' : '') + disabledAttr + '>' + lbl + '</option>';\n"
                "      }).join('');\n",
                "v2.9.7",
            ),
            "2.9.7",
        )
        self.assertIn("realmKeyChoices(row.realm)", choices)
        self.assertNotIn("REALM_CHOICES.concat", choices)
        self.assertIn("const scopeVal = row.pool_scope || '';", choices)
        self.assertIn("disabledAttr", choices)
        self.assertLess(choices.index("realmKeyChoices"), choices.index("scopeVal"))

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
            self.assertIn('a.Realm == "raccoon" || a.Realm == "quwork"', merged)
            self.assertNotIn("phanthy", merged)
            self.assertIn("first = timing.first", merged)
            self.assertEqual(merged.count("first = 0"), 1)

    def test_checkin_state_today_dedupe_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "tests"))
            path = os.path.join(tmp, "tests", "_test_checkin_state.py")
            text = (
                "    def test_prev_checkin_keeps_its_own_updated_iso(self):\n"
                "        import wb_time\n"
                '        today = wb_time.strftime("%Y-%m-%d")\n'
                "        with tempfile.TemporaryDirectory() as directory:\n"
                '            account.realm = "intl"\n'
                '            today = wb_time.strftime("%Y-%m-%d")\n'
            )
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_checkin_state_today()
                again = S.ensure_checkin_state_today()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["tests/_test_checkin_state.py"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertNotIn("        import wb_time\n", merged)
            self.assertEqual(merged.count('today = wb_time.strftime("%Y-%m-%d")'), 1)
            self.assertIn('account.realm = "intl"', merged)

    def test_dashboard_worker_style_cleanup_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "frontend")
            os.makedirs(directory)
            path = os.path.join(directory, "dashboard.html")
            text = (
                "#chatScheduling{min-width:0}\n"
                + S.DASHBOARD_WORKER_LOCAL_CSS
                + "</style>\n"
                '<div class="settings-worker-custom"></div>\n'
                '<div class="settings-worker-monitor"></div>\n'
            )
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_dashboard_worker_styles()
                again = S.ensure_dashboard_worker_styles()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["frontend/dashboard.html"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertNotIn("worker-mode-head", merged)
            self.assertIn("#chatScheduling{min-width:0}", merged)
            self.assertIn("settings-worker-custom", merged)

    def test_dashboard_quwork_settings_group_is_normalized_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "frontend")
            os.makedirs(directory)
            path = os.path.join(directory, "dashboard.html")
            text = (
                '    <section data-cat="network" data-settings-group="api" '
                'data-setting-keywords="quwork qurwork QuWork 网页积分">\n'
            )
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_dashboard_quwork_settings_group()
                again = S.ensure_dashboard_quwork_settings_group()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["frontend/dashboard.html"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertIn('data-cat="api" data-settings-group="api"', merged)
            self.assertNotIn('data-cat="network"', merged)

    def test_deep_engine_fallback_unification_removes_dead_lookup_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = (
                "\tfallbackActive := false\n"
                "\tload := func() {\n"
                "\t\tlookupModel := requested\n"
                "\t\tif fallbackActive {\n"
                "\t\t\tlookupModel = initialModel\n"
                "\t\t}\n"
                "\t\t_ = lookupModel\n"
                "\t}\n"
            )
            path = self._write_engine(tmp, text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                with self.assertRaises(SystemExit):
                    # `_ = lookupModel` 说明还有真实引用，不能悄悄删声明。
                    S.ensure_deep_engine_fallback_unification()
            finally:
                os.chdir(old)
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text.replace("\t\t_ = lookupModel\n", ""))
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_deep_engine_fallback_unification()
                again = S.ensure_deep_engine_fallback_unification()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["gateway/cmd/wb-gateway/deep_engine.go"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertNotIn("lookupModel", merged)
            self.assertNotIn("fallbackActive", merged)
            self.assertIn("load := func()", merged)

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

    def test_provider_first_measurement_v290_replayed_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_engine(
                tmp, "\twritten.onContent = func() {}\n" + S.PROVIDER_FIRST_ELSE_OLD_V290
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
            self.assertIn(S.PROVIDER_FIRST_ELSE_NEW_V290, merged)
            self.assertIn("timing.truncatedToolCall", merged)
            self.assertIn('a.Realm == "raccoon" || a.Realm == "quwork"', merged)
            self.assertEqual(merged.count("first = 0"), 1)

    def test_wb_accounts_pick_rotation_is_replayed_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "backend")
            os.makedirs(directory)
            path = os.path.join(directory, "wb_accounts.py")
            text = (
                "class AccountPool(object):\n"
                "    def _pick_from(self, snapshot, exclude, model, page=None):\n"
                "        return None\n"
                "\n"
                "    def pick(self, realm=None, exclude=None, model=None, page=None, allowed=None,\n"
                "             scope=None):\n"
                "        exclude = exclude or set()\n"
                "        with self._lock:\n"
                "            snapshot = [a for a in self.accounts if not realm or a.realm == realm]\n"
                "        if scope is not None:\n"
                "            snapshot = [a for a in snapshot if wb_pool_scope.in_scope(a, scope)]\n"
                "        if allowed is not None:\n"
                "            snapshot = [a for a in snapshot if a.uid in allowed]\n"
                "        if page is not None:\n"
                "            snapshot = self._page_slice(snapshot, page)\n"
                "        if not snapshot:\n"
                "            return None\n"
                "        now_ts = time.time()\n"
                "        warming = [a for a in snapshot if a.in_login_warmup(now_ts)]\n"
                "        if not warming or len(warming) == len(snapshot):\n"
                "            return self._pick_from(snapshot, exclude, model, page=page)\n"
                "        mature = [a for a in snapshot if not a.in_login_warmup(now_ts)]\n"
                "        account = self._pick_from(mature, exclude, model, page=page)\n"
                "        if account is not None:\n"
                "            return account\n"
                "        return self._pick_from(warming, exclude, model, page=page)\n"
                "\n"
                "    def _pick_expiring_today_first(self, snapshot, exclude, model):\n"
                "        return None\n"
            )
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_wb_accounts_pick_rotation()
                again = S.ensure_wb_accounts_pick_rotation()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["backend/wb_accounts.py"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertIn(S.WB_ACCOUNTS_ROTATION_PICK_BLOCK, merged)
            self.assertEqual(merged.count('getattr(allowed, "rotation_order", None)'), 1)
            self.assertIn("in_login_warmup", merged)
            self.assertLess(merged.index('rotation_order'), merged.index("if page is not None:"))
            compile(merged, "<merged>", "exec")

    def test_wb_accounts_pick_rotation_fails_when_anchor_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "backend")
            os.makedirs(directory)
            with io.open(os.path.join(directory, "wb_accounts.py"), "w",
                         encoding="utf-8", newline="\n") as handle:
                handle.write(
                    "class AccountPool(object):\n"
                    "    def pick(self, realm=None, exclude=None, model=None, page=None, allowed=None,\n"
                    "             scope=None):\n"
                    "        return None\n"
                )
            old = os.getcwd()
            try:
                os.chdir(tmp)
                with self.assertRaises(SystemExit) as caught:
                    S.ensure_wb_accounts_pick_rotation()
            finally:
                os.chdir(old)
            self.assertIn("allowed/page 锚点", str(caught.exception))

    def test_realm_fallback_routing_and_quwork_overlay_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "backend")
            os.makedirs(directory)
            path = os.path.join(directory, "wb_realm_fallback.py")
            text = (
                "def _open_realm_first(payload, session_key, requested, realm, plan, legacy_first,\n"
                "                      allowed_accounts, primary_opener, kwargs):\n"
                "    while True:\n"
                "        for index, target in enumerate(plan):\n"
                "            try:\n"
                '                if (target in ("codearts", "raccoon") and index == 0\n'
                "                        and hops == 0 and primary_opener is not None):\n"
                "                    pass\n"
                '                elif target == "raccoon":\n'
                "                    stream, account, effort = _open_raccoon(body, session_key, allowed_accounts)\n"
                "                else:\n"
                "                    pass\n"
                '                served = (target if target in ("codearts", "raccoon")\n'
                '                          else str(getattr(account, "realm", "") or target))\n'
                "            except Exception:\n"
                "                pass\n"
                "\n"
                "def open_cross_upstream(payload, session_key, requested, realm, plan,\n"
                "                        legacy_first, allowed_accounts, primary_opener, kwargs):\n"
                "    if True:\n"
                "        return _open_realm_first(payload, session_key, requested, realm, plan,\n"
                "                                 legacy_first, allowed_accounts, primary_opener, kwargs)\n"
            )
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_realm_fallback_routing_and_quwork()
                again = S.ensure_realm_fallback_routing_and_quwork()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["backend/wb_realm_fallback.py"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertIn("routing_order=None):", merged)
            self.assertIn("routing_order=routing_order)", merged)
            self.assertIn('("codearts", "raccoon", "quwork")', merged)
            self.assertIn('elif target == "quwork":', merged)
            self.assertIn("_open_quwork(body, session_key, allowed_accounts)", merged)
            compile(merged, "<merged-realm-fallback>", "exec")

    def test_dispatch_rotation_slow_mode_overlay_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "gateway", "internal", "dispatch")
            os.makedirs(directory)
            path = os.path.join(directory, "dispatch.go")
            text = (
                "func f() {\n"
                "\tif rotation != nil {\n"
                "\t\tfor position, uid := range rotation {\n"
                "\t\t\ta := byUID[uid]\n"
                "\t\t\tif limit > 0 && p.accounts[a.UID] >= limit {\n"
                "\t\t\t\tcontinue\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
            )
            with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            old = os.getcwd()
            try:
                os.chdir(tmp)
                first = S.ensure_dispatch_rotation_slow_mode()
                again = S.ensure_dispatch_rotation_slow_mode()
            finally:
                os.chdir(old)
            self.assertEqual(first, ["gateway/internal/dispatch/dispatch.go"])
            self.assertEqual(again, [])
            with io.open(path, encoding="utf-8") as handle:
                merged = handle.read()
            self.assertIn("slow[0].EffectiveLimit(limit, a.MaxConcurrent)", merged)
            self.assertIn("if accLimit > 0 && p.accounts[a.UID] >= accLimit", merged)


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
