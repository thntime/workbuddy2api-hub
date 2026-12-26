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

    def test_new_conflict_rules_are_registered(self):
        for path in (
            "backend/wb_accounts.py",
            "backend/wb_codearts.py",
            "frontend/dashboard.html",
            "gateway/cmd/wb-gateway/catalog_metadata.go",
            "gateway/internal/dispatch/dispatch.go",
        ):
            self.assertIn(path, S.CONFLICT_RULES)
            self.assertIn(path, S.CONFLICT_MERGERS)
        S.check_conflict_paths(["backend/wb_accounts.py", "backend/wb_codearts.py",
                                "frontend/dashboard.html",
                                "gateway/cmd/wb-gateway/catalog_metadata.go",
                                "gateway/internal/dispatch/dispatch.go"])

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
