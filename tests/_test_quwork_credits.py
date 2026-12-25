# -*- coding: utf-8 -*-
"""QuWork 第五出口：积分（balance/refresh）与每日签到（status/claim/排程）测试。"""
import json
import os
import select
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "backend"))

from _isolated_dirs import isolated_data_dirs  # noqa: E402

_TMP = isolated_data_dirs("wb-quwork-credits-")
ACCOUNTS = os.environ["ACCOUNTS_DIR"]

import wb_quwork as Q  # noqa: E402
import wb_activity  # noqa: E402
import wb_settings  # noqa: E402
from _fake_quwork import patch_quwork_module, start_server, stop_server  # noqa: E402

srv, state, base = start_server()
restore = patch_quwork_module(Q, base)


def _clear_accounts():
    path = os.path.join(ACCOUNTS, "quwork")
    if os.path.isdir(path):
        shutil.rmtree(path)
    Q.invalidate_pool()


def _import(uid=123, token="access-a", llm="sk-fake-quwork"):
    state["uid"] = uid
    return Q.import_credentials(Q.load_config(ACCOUNTS), {
        "accessToken": token, "llmToken": llm,
        "expiresAt": 4102444800000,
        "user": {"id": uid, "username": "tester"},
    })


class _FakeSocks5(object):
    """最小 SOCKS5 CONNECT 代理：记录被访问的上游地址并原样转发 TCP。

    仅监听 127.0.0.1，给「账号请求确实走了 acct.proxy」的离线用例当证据。
    """

    def __init__(self):
        self.targets = []
        self._stop = False
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(32)
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._stop = True
        try:
            self._sock.close()
        except OSError:
            pass

    def _accept(self):
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    @staticmethod
    def _recv_exact(sock, size):
        buf = b""
        while len(buf) < size:
            chunk = sock.recv(size - len(buf))
            if not chunk:
                raise OSError("closed")
            buf += chunk
        return buf

    def _handle(self, conn):
        remote = None
        try:
            head = self._recv_exact(conn, 2)
            if head[0] != 5:
                return
            self._recv_exact(conn, head[1])
            conn.sendall(b"\x05\x00")
            req = self._recv_exact(conn, 4)
            if req[0] != 5 or req[1] != 1:
                return
            if req[3] == 1:
                host = socket.inet_ntoa(self._recv_exact(conn, 4))
            elif req[3] == 3:
                size = self._recv_exact(conn, 1)[0]
                host = self._recv_exact(conn, size).decode("ascii")
            else:
                return
            port = struct.unpack("!H", self._recv_exact(conn, 2))[0]
            self.targets.append((host, port))
            remote = socket.create_connection((host, port), timeout=10)
            conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            while True:
                readable, _, _ = select.select([conn, remote], [], [], 15)
                if not readable:
                    break
                for sock in readable:
                    data = sock.recv(65536)
                    if not data:
                        return
                    (remote if sock is conn else conn).sendall(data)
        except Exception:
            return
        finally:
            for sock in (conn, remote):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass


def tearDownModule():
    restore()
    stop_server(srv)


class QuWorkCreditsTests(unittest.TestCase):
    def setUp(self):
        _clear_accounts()
        Q.save_config(ACCOUNTS, {"enabled": True, "credits_auto_claim": True})
        state.update({"uid": 123, "credit": "100.5", "can_claim": True,
                      "claimed": False, "consecutive_days": 2,
                      "next_refresh_at": int(time.time()) + 3600,
                      "status_calls": 0, "claim_calls": 0, "refresh_calls": 0,
                      "claim_fails": False, "fail_self": False,
                      "chat_mode": "text"})
        self.activity_dir = tempfile.mkdtemp(prefix="wb-quwork-activity-")
        wb_activity.set_data_dir(self.activity_dir)
        self.addCleanup(wb_activity.set_data_dir, None)
        self.addCleanup(shutil.rmtree, self.activity_dir, True)

    def activity(self, **kwargs):
        kwargs.setdefault("range_key", "all")
        kwargs.setdefault("usage_dir", self.activity_dir)
        return wb_activity.query(**kwargs)

    def test_credit_balance_update(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        state["credit"] = "88.25"
        res = Q.refresh_credits(cfg)
        self.assertEqual(res["refreshed"], ["123"])
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        self.assertEqual(acct.available_credits(), 88.25)
        detail = Q.credit_detail(cfg, "123")
        self.assertEqual(detail["credits"], 88.25)
        self.assertEqual(detail["channel"], "quwork")
        self.assertEqual(detail["detail"]["limited"], 10.0)
        self.assertEqual(detail["detail"]["permanent"], 90.5)

    def test_usage_log_is_fetched_signed_and_cached(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        state["usage_calls"] = 0
        state["usage_items"] = [
            {"id": 3, "created_at": 1798161954, "type": 2, "points": "0.23", "model_name": "deepseek-flash"},
            {"id": 2, "created_at": 1798128118, "type": 1, "points": "100", "model_name": ""},
            {"id": 1, "created_at": 1798041711, "type": 6, "points": "0.5", "model_name": ""},
        ]
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        usage = Q.fetch_usage(acct, cfg, page=1, page_size=10)
        self.assertEqual(usage["total"], 3)
        self.assertFalse(usage["has_more"])
        self.assertEqual([item["id"] for item in usage["items"]], [3, 2, 1])
        self.assertEqual(usage["items"][0]["type_label"], "消费")
        self.assertEqual(usage["items"][0]["points"], -0.23)
        self.assertEqual(usage["items"][1]["type_label"], "充值")
        self.assertEqual(usage["items"][1]["points"], 100.0)
        self.assertEqual(usage["items"][2]["type_label"], "退款")
        self.assertEqual(usage["items"][2]["points"], 0.5)
        self.assertTrue(any("/api/log/self/usage?" in r["path"] for r in state["requests"]))
        self.assertEqual(state["usage_calls"], 1)

        # 打开明细先用缓存；refresh=True 才请求上游余额和积分流水。
        before = state["usage_calls"]
        detail = Q.credit_detail(cfg, "123")
        self.assertIsNone(detail["usage"])
        detail = Q.credit_detail(cfg, "123", refresh=True, page=1, page_size=10)
        self.assertEqual(detail["credits"], 100.5)
        self.assertEqual(detail["usage"]["total"], 3)
        self.assertEqual(detail["usage"]["items"][0]["points"], -0.23)
        self.assertEqual(state["usage_calls"], before + 1)
        cached = Q.credit_detail(cfg, "123")
        self.assertEqual(cached["usage"]["total"], 3)
        self.assertEqual(state["usage_calls"], before + 1)

    def test_usage_log_pagination_and_type_filter(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        state["usage_items"] = [
            {"id": 3, "created_at": 1798161954, "type": 2, "points": "0.23", "model_name": "deepseek-flash"},
            {"id": 2, "created_at": 1798128118, "type": 1, "points": "100", "model_name": ""},
            {"id": 1, "created_at": 1798041711, "type": 2, "points": "0.5", "model_name": "glm-5.3-flash"},
        ]
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        page1 = Q.fetch_usage(acct, cfg, page=1, page_size=1, type_id=2)
        self.assertEqual(page1["total"], 2)
        self.assertEqual(page1["type"], 2)
        self.assertEqual([item["id"] for item in page1["items"]], [3])
        self.assertTrue(page1["has_more"])
        page2 = Q.fetch_usage(acct, cfg, page=2, page_size=1, type_id=2)
        self.assertEqual([item["id"] for item in page2["items"]], [1])
        self.assertFalse(page2["has_more"])
        ranged = Q.fetch_usage(acct, cfg, page=1, page_size=10,
                               start_timestamp=1798120000, end_timestamp=1798129000)
        self.assertEqual([item["id"] for item in ranged["items"]], [2])
        self.assertEqual(ranged["start_timestamp"], 1798120000)
        self.assertEqual(ranged["end_timestamp"], 1798129000)
        self.assertTrue(any("start_timestamp=1798120000" in r["path"] for r in state["requests"]))

    def test_checkin_claim_and_schedule(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        res = Q.checkin(cfg, "123")
        self.assertTrue(res["ok"])
        self.assertEqual(res["checked"], 1)
        row = res["results"][0]
        self.assertEqual(row["status"], "claimed")
        self.assertEqual(row["points"], 100)
        self.assertGreaterEqual(state["claim_calls"], 1)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        self.assertTrue(acct.checked_in_today())
        # 签到后下一次是次日随机窗口，不是服务端零点刷新时刻
        self.assertGreater(acct.next_checkin_at, time.time() + 600)
        self.assertLess(acct.next_checkin_at, time.time() + 36 * 3600)

        # 第二次：status 已经被假上游改成 claimed → already_claimed
        again = Q.checkin(cfg, "123")
        self.assertEqual(again["results"][0]["status"], "already_claimed")
        self.assertTrue(again["results"][0]["ok"])

    def test_due_checkin_respects_next_refresh(self):
        _import()
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        acct.next_checkin_at = time.time() + 3600
        self.assertEqual(Q.run_due_checkins(ACCOUNTS), 0)
        acct.next_checkin_at = time.time() - 1
        self.assertEqual(Q.run_due_checkins(ACCOUNTS), 1)

    def test_access_token_refresh(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        acct.auth["expires_at"] = int((time.time() + 10) * 1000)
        before = state["refresh_calls"]
        Q.ensure_access_token(acct, cfg)
        self.assertGreater(state["refresh_calls"], before)
        self.assertEqual(acct.access_token(), "access-refreshed")

    def test_credit_sync_touches_quwork(self):
        import wb_credit_sync
        self.assertEqual(wb_credit_sync.MIN_INTERVAL_BY_REALM.get("quwork"), 60.0)
        self.assertIn("quwork", wb_credit_sync.MIN_INTERVAL_BY_REALM)
        sync = wb_credit_sync.CreditAutoSync(object())
        sync._pending[("quwork", "123")] = {
            "first": 0, "last": 0, "items": [((1, "k"), 10.0), ((2, "k"), 30.0)]}
        sync._baseline[("quwork", "123")] = 100.5
        got = []
        sync._backfill_ledger = lambda allocs: (got.extend(allocs), len(allocs))[1]
        sync._process_key(("quwork", "123"), time.monotonic(), refreshed=(True, 100.3))
        self.assertEqual(len(got), 2)
        self.assertAlmostEqual(sum(a[1] for a in got), 0.2, places=6)

    # ------------------------------------------------------------------
    # 只读探测
    # ------------------------------------------------------------------
    RESULT_FIELDS = {"uid", "ok", "status", "message", "checked_at",
                     "consecutive_days", "next_refresh_at", "next_checkin_at"}

    def test_probe_is_read_only_and_matches_checkin_result_shape(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        res = Q.probe(cfg, "123")
        self.assertIs(res["ok"], True)
        self.assertEqual(res["total"], 1)
        row = res["results"][0]
        self.assertEqual(set(row), self.RESULT_FIELDS)
        self.assertEqual(row["uid"], "123")
        self.assertEqual(row["status"], "claimable")
        self.assertIs(row["ok"], False)
        self.assertTrue(row["message"])
        self.assertEqual(state["claim_calls"], 0)
        self.assertGreaterEqual(state["status_calls"], 1)
        # 只读：不写 checked_in、不写 checkin 摘要、不动 next_checkin_at
        self.assertFalse(acct.auth.get("checked_in"))
        self.assertIsNone(acct.checkin)
        self.assertEqual(acct.next_checkin_at, 0.0)
        self.assertFalse(acct.checked_in_today())

        # 已领：ok=True，仍不 POST claim
        state.update({"can_claim": False, "claimed": True})
        row = Q.probe(cfg, "123")["results"][0]
        self.assertEqual(row["status"], "already_claimed")
        self.assertIs(row["ok"], True)
        self.assertEqual(state["claim_calls"], 0)
        self.assertFalse(acct.auth.get("checked_in"))

        # 不可领
        state.update({"can_claim": False, "claimed": False})
        row = Q.probe(cfg, "123")["results"][0]
        self.assertEqual(row["status"], "not_claimable")
        self.assertIs(row["ok"], False)
        self.assertEqual(state["claim_calls"], 0)

        # 需绑微信（假上游固定字段里没有，用 mock 的 status 响应）
        with mock.patch.object(Q, "_daily_call", return_value={
                "can_claim": False, "claimed": False, "wechat_required": True,
                "next_refresh_at": 0, "consecutive_days": 0}):
            row = Q.probe(cfg, "123")["results"][0]
        self.assertEqual(row["status"], "wechat_required")
        self.assertIs(row["ok"], False)
        self.assertEqual(state["claim_calls"], 0)

        # 上游错误 -> 单号 status=error/ok=False，顶层仍是 ok=true
        with mock.patch.object(Q, "_daily_call",
                               side_effect=Q.QuWorkUnavailable("fake status down")):
            res = Q.probe(cfg, "123")
        self.assertIs(res["ok"], True)
        row = res["results"][0]
        self.assertEqual(set(row), self.RESULT_FIELDS)
        self.assertEqual(row["status"], "error")
        self.assertIs(row["ok"], False)
        self.assertIn("fake status down", row["message"])
        self.assertEqual(state["claim_calls"], 0)
        self.assertFalse(acct.auth.get("checked_in"))
        self.assertIsNone(acct.checkin)

    def test_probe_targets_uid_uids_and_skips_ineligible_only_when_all(self):
        _import(123, "access-a", "sk-a")
        _import(456, "access-b", "sk-b")
        _import(789, "access-c", "sk-c")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        pool.disable("123", reason="test")
        pool.set_tasks_enabled("789", False)
        cfg = Q.load_config(ACCOUNTS)

        # 不传 uid/uids：只探测启用且开着任务的账号
        res = Q.probe(cfg)
        self.assertEqual(res["total"], 1)
        self.assertEqual([r["uid"] for r in res["results"]], ["456"])

        # 显式 uid 即使已停用/关了任务也探测该号
        before = state["status_calls"]
        res = Q.probe(cfg, "123")
        self.assertEqual([r["uid"] for r in res["results"]], ["123"])
        self.assertEqual(state["status_calls"], before + 1)
        res = Q.probe(cfg, uids=["789"])
        self.assertEqual([r["uid"] for r in res["results"]], ["789"])

        # uids 只探测列表里的号；uid+uids 取并集
        res = Q.probe(cfg, uids=["456"])
        self.assertEqual([r["uid"] for r in res["results"]], ["456"])
        res = Q.probe(cfg, "123", uids=["456"])
        self.assertEqual({r["uid"] for r in res["results"]}, {"123", "456"})
        self.assertEqual(res["total"], 2)

        # 未知 uid：不编造结果，也不打上游
        before = state["status_calls"]
        res = Q.probe(cfg, "no-such-uid")
        self.assertEqual(res, {"ok": True, "total": 0, "results": []})
        self.assertEqual(state["status_calls"], before)

    # ------------------------------------------------------------------
    # 活动记录
    # ------------------------------------------------------------------
    def test_manual_checkin_and_due_scheduler_write_quwork_activity(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        res = Q.checkin(cfg, "123")
        self.assertTrue(res["ok"])
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["realm"], "quwork")
        self.assertEqual(rows[0]["task"], "checkin")
        self.assertEqual(rows[0]["trigger"], "manual")
        self.assertEqual(rows[0]["uid"], "123")
        self.assertTrue(rows[0]["ok"])
        self.assertIn("签到成功", rows[0]["message"])
        self.assertEqual(set(rows[0]), {"ts", "uid", "nickname", "realm", "task",
                                       "trigger", "ok", "message"})

        # 调度路径：下一轮到点后由 run_due_checkins 真实签到一次
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        acct.next_checkin_at = time.time() - 1
        state.update({"can_claim": True, "claimed": False})
        self.assertEqual(Q.run_due_checkins(ACCOUNTS), 1)
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["trigger"], "scheduler")
        self.assertEqual(rows[0]["realm"], "quwork")
        self.assertTrue(rows[0]["ok"])
        self.assertIn("签到成功", rows[0]["message"])

        # 可领但未自动领取：如实记 claimable / ok=False
        Q.save_config(ACCOUNTS, {"enabled": True, "credits_auto_claim": False})
        cfg = Q.load_config(ACCOUNTS)
        state.update({"can_claim": True, "claimed": False})
        res = Q.checkin(cfg, "123")
        self.assertEqual(res["results"][0]["status"], "claimable")
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["trigger"], "manual")
        self.assertFalse(rows[0]["ok"])
        self.assertIn("今日可领", rows[0]["message"])

        # 领取失败：status=claim_failed 也如实记
        Q.save_config(ACCOUNTS, {"enabled": True, "credits_auto_claim": True})
        cfg = Q.load_config(ACCOUNTS)
        state.update({"can_claim": True, "claimed": False, "claim_fails": True})
        res = Q.checkin(cfg, "123")
        self.assertEqual(res["results"][0]["status"], "claim_failed")
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 4)
        self.assertFalse(rows[0]["ok"])
        self.assertIn("already taken", rows[0]["message"])

    def test_checkin_without_targets_skips_disabled_and_tasks_off(self):
        _import(123, "access-a", "sk-a")
        _import(456, "access-b", "sk-b")
        _import(789, "access-c", "sk-c")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        pool.disable("123", reason="test")
        pool.set_tasks_enabled("456", False)
        cfg = Q.load_config(ACCOUNTS)
        res = Q.checkin(cfg)
        self.assertEqual([r["uid"] for r in res["results"]], ["789"])
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["checked"], 1)
        self.assertTrue(res["ok"])
        # 显式 uid 单签仍允许停用/关任务的号
        state.update({"can_claim": True, "claimed": False})
        res = Q.checkin(cfg, "123")
        self.assertEqual([r["uid"] for r in res["results"]], ["123"])
        self.assertEqual(res["checked"], 1)

    def test_probe_records_manual_activity_and_scheduler_exception_records_error(self):
        _import()
        cfg = Q.load_config(ACCOUNTS)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        # probe 也写活动历史：task=checkin、trigger=manual、ok 同 result，message 带“探测：”
        Q.probe(cfg, "123")
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["realm"], "quwork")
        self.assertEqual(rows[0]["task"], "checkin")
        self.assertEqual(rows[0]["trigger"], "manual")
        self.assertFalse(rows[0]["ok"])
        self.assertIn("探测：", rows[0]["message"])
        self.assertIn("今日可领", rows[0]["message"])
        # 探测仍是只读：不落 account.checkin / checked_in / next_checkin_at
        self.assertIsNone(acct.checkin)
        self.assertFalse(acct.auth.get("checked_in"))
        self.assertEqual(acct.next_checkin_at, 0.0)
        # 已领状态下探测 → result["ok"]=True，历史行 ok=True
        state.update({"can_claim": False, "claimed": True})
        Q.probe(cfg, "123")
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["ok"])
        self.assertEqual(rows[0]["trigger"], "manual")
        self.assertIn("探测：", rows[0]["message"])
        self.assertIn("今日已签到", rows[0]["message"])
        self.assertIsNone(acct.checkin)
        self.assertFalse(acct.auth.get("checked_in"))
        # 调度时上游失败（含异常路径）也要有一条 error 记录
        state.update({"can_claim": True, "claimed": False})
        with mock.patch.object(Q, "_daily_call",
                               side_effect=Q.QuWorkUnavailable("scheduler down")):
            acct.next_checkin_at = time.time() - 1
            self.assertEqual(Q.run_due_checkins(ACCOUNTS), 0)
        rows = self.activity(task="checkin", uid="123")["rows"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["trigger"], "scheduler")
        self.assertEqual(rows[0]["realm"], "quwork")
        self.assertFalse(rows[0]["ok"])
        self.assertIn("scheduler down", rows[0]["message"])

    def test_record_attempt_reads_message_and_keeps_old_precedence(self):
        class _Acct(object):
            uid = "q1"
            nickname = "QuWork Tester"
            realm = "quwork"

        row = wb_activity.record_attempt(
            _Acct(), wb_activity.TASK_CHECKIN, "manual",
            {"ok": False, "status": "claimable", "message": "今日可领，尚未领取"})
        self.assertEqual(row["message"], "今日可领，尚未领取")
        self.assertEqual(row["realm"], "quwork")
        self.assertFalse(row["ok"])

        # 旧调用方的 msg / error 优先级保持不变
        row = wb_activity.record_attempt(
            _Acct(), wb_activity.TASK_CHECKIN, "manual",
            {"ok": True, "msg": "旧 msg", "message": "新 message"})
        self.assertEqual(row["message"], "旧 msg")
        row = wb_activity.record_attempt(
            _Acct(), wb_activity.TASK_CHECKIN, "scheduler",
            {"ok": False, "error": "旧 error"})
        self.assertEqual(row["message"], "旧 error")

        rows = self.activity(task="checkin", uid="q1")["rows"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["realm"] == "quwork" for r in rows))
        self.assertTrue(all("message" in r for r in rows))

    # ------------------------------------------------------------------
    # 权重与保留积分
    # ------------------------------------------------------------------
    def test_weight_changes_pick_and_weight_one_keeps_old_order(self):
        _import(123, "access-a", "sk-a")
        _import(456, "access-b", "sk-b")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        model = "deepseek-flash"
        # 权重全为 1：旧行为（同负载未知额度按 uid，接着按 last_used 轮转）
        self.assertEqual(pool.pick(model=model).uid, "123")
        a = pool.get("123")
        self.assertTrue(pool.acquire(a))
        pool.release(a)
        self.assertEqual(pool.pick(model=model).uid, "456")

        # 权重 2:3：高权重号第一个被选，10 次里严格 4:6
        pool.set_weight("123", 2)
        pool.set_weight("456", 3)
        picks = [pool.pick(model=model).uid for _ in range(10)]
        self.assertEqual(picks[0], "456")
        self.assertEqual(picks.count("123"), 4)
        self.assertEqual(picks.count("456"), 6)

        # 高权重号独享优先层；并发上限仍受 max_concurrent 约束
        pool.set_weight("123", 5)
        pool.set_weight("456", 1)
        self.assertEqual({pool.pick(model=model).uid for _ in range(5)}, {"123"})
        self.assertTrue(pool.acquire(a))
        self.assertTrue(pool.acquire(a))
        self.assertEqual(pool.pick(model=model).uid, "456")
        pool.release(a)
        pool.release(a)
        self.assertEqual(pool.pick(model=model).uid, "123")

        # 会话粘性优先于权重；粘住的号满了以后回落到高权重号
        b = pool.get("456")
        pool.bind_session("sess-weight", "456")
        self.assertEqual(pool.pick(model=model, session_key="sess-weight").uid, "456")
        self.assertTrue(pool.acquire(b))
        self.assertTrue(pool.acquire(b))
        self.assertEqual(pool.pick(model=model, session_key="sess-weight").uid, "123")
        pool.release(b)
        pool.release(b)

        # 权重落盘：重载池后仍生效
        Q.invalidate_pool(ACCOUNTS)
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        self.assertEqual(pool.get("123").weight, 5)
        self.assertEqual(pool.get("456").weight, 1)
        self.assertEqual(pool.pick(model=model).uid, "123")

    def test_reserve_credits_blocks_pick_and_unknown_balance_does_not(self):
        _import(123, "access-a", "sk-a")
        _import(456, "access-b", "sk-b")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        model = "deepseek-flash"
        a = pool.get("123")
        self.assertTrue(pool.set_reserve_credits("123", 100.5))
        # 余额 == 阈值也算到线
        self.assertTrue(a.reserve_hit())
        self.assertFalse(a.healthy())
        self.assertEqual(pool.pick(model=model).uid, "456")
        # 粘性指向被保留的号也不能绕过
        pool.bind_session("sess-reserve", "123")
        self.assertEqual(pool.pick(model=model, session_key="sess-reserve").uid, "456")

        # 落盘并重载：保留积分仍生效
        Q.invalidate_pool(ACCOUNTS)
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        a = pool.get("123")
        self.assertEqual(a.reserve_credits, 100.5)
        self.assertTrue(a.reserve_hit())
        self.assertEqual(pool.pick(model=model).uid, "456")

        # 余额高于阈值 -> 恢复可选
        a.auth["credit"] = 100.51
        self.assertFalse(a.reserve_hit())
        self.assertTrue(a.healthy())
        self.assertEqual(pool.pick(model=model).uid, "123")

        # 余额未知不触发
        a.auth["credit"] = None
        self.assertIsNone(a.available_credits())
        self.assertFalse(a.reserve_hit())
        self.assertTrue(a.healthy())
        self.assertEqual(pool.pick(model=model).uid, "123")

        # 阈值为 0 = 不设保留线；但已知零积分仍按新口径判不可用
        a.reserve_credits = 0
        a.auth["credit"] = 0.0
        self.assertFalse(a.reserve_hit())
        self.assertFalse(a.healthy())

        # 全部到线 -> 没有可选账号
        a.reserve_credits = 100.5
        a.auth["credit"] = 10
        b = pool.get("456")
        pool.set_reserve_credits("456", 50)
        b.auth["credit"] = 50
        self.assertIsNone(pool.pick(model=model))

    def test_stats_healthy_excludes_reserve_hit_accounts(self):
        _import(123, "access-a", "sk-a")
        _import(456, "access-b", "sk-b")
        _import(789, "access-c", "sk-c")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        self.assertEqual(pool.stats()["healthy"], 3)
        self.assertEqual(pool.stats()["reserved"], 0)
        pool.set_reserve_credits("123", 100.5)
        stats = pool.stats()
        self.assertEqual(stats["reserved"], 1)
        self.assertEqual(stats["healthy"], 2)
        # overview.stats.healthy 必须等于各号 healthy() 为 True 的计数
        self.assertEqual(stats["healthy"],
                         sum(1 for a in pool.accounts if a.healthy()))
        ov = Q.overview(Q.load_config(ACCOUNTS), force=True)
        self.assertEqual(ov["stats"]["healthy"],
                         sum(1 for a in pool.accounts if a.healthy()))
        self.assertEqual(ov["stats"]["healthy"], 2)
        self.assertEqual(ov["stats"]["reserved"], 1)
        # 停用号仍归 disabled，不重复计入 reserved；healthy 仍等于逐号 healthy()
        pool.disable("456", reason="test")
        stats = pool.stats()
        self.assertEqual((stats["healthy"], stats["reserved"], stats["disabled"]),
                         (1, 1, 1))
        self.assertEqual(stats["healthy"],
                         sum(1 for a in pool.accounts if a.healthy()))
        # 余额未知不触发保留线 → 恢复 healthy
        pool.get("123").auth["credit"] = None
        stats = pool.stats()
        self.assertEqual((stats["healthy"], stats["reserved"]), (2, 0))
        self.assertEqual(stats["healthy"],
                         sum(1 for a in pool.accounts if a.healthy()))

    # ------------------------------------------------------------------
    # 代理槽：视图、保存/清空、重读、账号级请求真正走 acct.proxy
    # ------------------------------------------------------------------
    def test_proxy_slot_persists_and_account_requests_use_it(self):
        proxy = _FakeSocks5()
        self.addCleanup(proxy.close)
        slot_url = "socks5://127.0.0.1:%d" % proxy.port
        wb_settings.set_proxy_slots(ACCOUNTS, [
            {"id": "slot-1", "url": slot_url, "enabled": True, "name": "fake"},
            {"id": "slot-off", "url": "socks5://127.0.0.1:9", "enabled": False},
        ])
        self.addCleanup(wb_settings.set_proxy_slots, ACCOUNTS, [])
        _import()
        cfg = Q.load_config(ACCOUNTS)
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        self.assertEqual(acct.proxy_slot, "")
        self.assertEqual(acct.proxy, "")
        ov_acct = Q.overview(cfg, force=True)["accounts"][0]
        self.assertIn("proxy_slot", ov_acct)
        self.assertIn("proxy", ov_acct)
        self.assertEqual(ov_acct["proxy_slot"], "")
        self.assertEqual(ov_acct["proxy"], "")

        # 未知槽 400（QuWorkBadRequest -> handle_admin 翻 400）
        with self.assertRaises(Q.QuWorkBadRequest):
            Q.set_proxy_slot(cfg, "123", "slot-nope")
        self.assertEqual(acct.proxy_slot, "")
        self.assertEqual(acct.proxy, "")

        # 保存到 auth 并立即生效
        saved = Q.set_proxy_slot(cfg, "123", "slot-1")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["uid"], "123")
        self.assertEqual(saved["proxy_slot"], "slot-1")
        self.assertEqual(saved["proxy"], slot_url)
        self.assertEqual(acct.proxy, slot_url)
        self.assertEqual(acct.auth.get("proxy_slot"), "slot-1")
        self.assertEqual(Q.overview(cfg, force=True)["accounts"][0]["proxy_slot"],
                         "slot-1")

        # 重读池（invalidate -> 重新 load）保持
        Q.invalidate_pool(ACCOUNTS)
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        self.assertEqual(acct.proxy_slot, "slot-1")
        self.assertEqual(acct.proxy, slot_url)

        # 旧 camelCase 字段 proxySlot 重读也认
        legacy = dict(acct.auth)
        legacy.pop("proxy_slot", None)
        legacy["proxySlot"] = "slot-1"
        acct.auth = Q.save_auth(ACCOUNTS, legacy)
        Q.invalidate_pool(ACCOUNTS)
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        self.assertEqual(acct.proxy_slot, "slot-1")
        self.assertEqual(acct.proxy, slot_url)

        # 设置刷新后 pool_for / load 重新解析：同 id 槽 URL 变了，proxy 跟着换
        other_url = "socks5://127.0.0.1:9"
        wb_settings.set_proxy_slots(ACCOUNTS, [
            {"id": "slot-1", "url": other_url, "enabled": True},
            {"id": "slot-off", "url": "socks5://127.0.0.1:9", "enabled": False},
        ])
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        self.assertEqual(pool.get("123").proxy, other_url)
        wb_settings.set_proxy_slots(ACCOUNTS, [
            {"id": "slot-1", "url": slot_url, "enabled": True},
            {"id": "slot-off", "url": "socks5://127.0.0.1:9", "enabled": False},
        ])
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        acct = pool.get("123")
        self.assertEqual(acct.proxy, slot_url)

        # --- 账号级请求确实经 SOCKS5 槽到达上游（非直连） ---
        before = len(proxy.targets)
        res = Q.fetch_balance(acct, cfg)
        self.assertTrue(res["ok"])
        self.assertGreater(len(proxy.targets), before)
        self.assertEqual(acct.available_credits(), 100.5)

        # access token 续期
        acct.auth["expires_at"] = int((time.time() + 10) * 1000)
        before, calls = len(proxy.targets), state["refresh_calls"]
        Q.ensure_access_token(acct, cfg)
        self.assertGreater(state["refresh_calls"], calls)
        self.assertGreater(len(proxy.targets), before)
        self.assertEqual(acct.access_token(), "access-refreshed")

        # 换 llmToken（latest-token）
        before, calls = len(proxy.targets), state["latest_token_calls"]
        Q.ensure_llm_token(acct, cfg, force=True)
        self.assertGreater(state["latest_token_calls"], calls)
        self.assertGreater(len(proxy.targets), before)

        # daily-reward status + claim
        before, calls = len(proxy.targets), state["claim_calls"]
        row = Q.checkin_account(acct, cfg, trigger="manual")
        self.assertEqual(row["status"], "claimed")
        self.assertGreater(state["claim_calls"], calls)
        self.assertGreater(len(proxy.targets), before)

        # chat（_client_chat_once 打开的流在持有期间也走同一代理连接）
        body = Q.build_chat_body({"model": "deepseek-flash",
                                  "messages": [{"role": "user", "content": "via proxy"}]},
                                 cfg)
        before, calls = len(proxy.targets), state["chat_calls"]
        stream, used, model = Q.open_chat(cfg, body)
        try:
            chunks = list(stream)
        finally:
            stream.close()
        self.assertEqual(used.uid, "123")
        self.assertEqual(model, "deepseek-flash")
        self.assertIn("你好，我是 QuWork。", b"".join(chunks).decode("utf-8"))
        self.assertGreater(state["chat_calls"], calls)
        self.assertGreater(len(proxy.targets), before)

        # 刷新余额与测试连接（fetch_balance 包装层）
        before = len(proxy.targets)
        refreshed = Q.refresh_credits(cfg)
        self.assertEqual(refreshed["refreshed"], ["123"])
        self.assertGreater(len(proxy.targets), before)
        before = len(proxy.targets)
        tested = Q.test_account(cfg, "123")
        self.assertTrue(tested["ok"])
        self.assertGreater(len(proxy.targets), before)

        # 绑到已停用的槽 -> proxy 为空，直连不再经过代理
        Q.set_proxy_slot(cfg, "123", "slot-off")
        self.assertEqual(acct.proxy, "")
        before = len(proxy.targets)
        self.assertTrue(Q.fetch_balance(acct, cfg)["ok"])
        self.assertEqual(len(proxy.targets), before)

        # 空串清空：返回 ok/uid/proxy_slot，auth 两套字段都清掉
        cleared = Q.set_proxy_slot(cfg, "123", "")
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["proxy_slot"], "")
        self.assertEqual(cleared["proxy"], "")
        self.assertEqual(acct.proxy_slot, "")
        self.assertEqual(acct.proxy, "")
        self.assertNotIn("proxy_slot", acct.auth)
        self.assertNotIn("proxySlot", acct.auth)
        before = len(proxy.targets)
        self.assertTrue(Q.fetch_balance(acct, cfg)["ok"])
        self.assertEqual(len(proxy.targets), before)
        Q.invalidate_pool(ACCOUNTS)
        self.assertEqual(Q.pool_for(ACCOUNTS, trigger_auto=False).get("123").proxy_slot, "")

    def test_removed_proxy_slot_unbinds_quwork_account(self):
        wb_settings.set_proxy_slots(ACCOUNTS, [
            {"id": "slot-1", "url": "socks5://127.0.0.1:9", "enabled": True}])
        self.addCleanup(wb_settings.set_proxy_slots, ACCOUNTS, [])
        _import()
        cfg = Q.load_config(ACCOUNTS)
        Q.set_proxy_slot(cfg, "123", "slot-1")
        pool = Q.pool_for(ACCOUNTS, trigger_auto=False)
        self.assertEqual(pool.get("123").proxy, "socks5://127.0.0.1:9")
        # 槽被删除（例如面板保存时移除）→ 解绑并清掉运行时 proxy
        removed = Q.drop_missing_proxy_bindings(ACCOUNTS, [])
        self.assertEqual(removed, 1)
        acct = pool.get("123")
        self.assertEqual(acct.proxy_slot, "")
        self.assertEqual(acct.proxy, "")
        self.assertNotIn("proxy_slot", acct.auth)
        self.assertNotIn("proxySlot", acct.auth)
        Q.invalidate_pool(ACCOUNTS)
        acct = Q.pool_for(ACCOUNTS, trigger_auto=False).get("123")
        self.assertEqual(acct.proxy_slot, "")
        self.assertEqual(acct.proxy, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
