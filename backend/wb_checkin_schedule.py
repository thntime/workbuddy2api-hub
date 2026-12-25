# -*- coding: utf-8 -*-
"""小浣熊 / QuWork 每账号每日随机签到时间与低积分阈值。"""
import datetime
import hashlib
import time

_BJ = datetime.timezone(datetime.timedelta(hours=8))
DEFAULT_START = "08:00"
DEFAULT_END = "22:00"


def _hm(text, fallback):
    try:
        h, m = str(text or fallback).split(":", 1)
        h, m = int(h), int(m)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h, m
    except (TypeError, ValueError):
        pass
    return _hm(fallback, fallback)


def get_window(accounts_dir, realm):
    try:
        import wb_settings
        raw = (wb_settings.load(accounts_dir).get("checkin_windows") or {}).get(realm) or {}
        start = _hm(raw.get("start"), DEFAULT_START)
        end = _hm(raw.get("end"), DEFAULT_END)
    except Exception:
        start, end = _hm(DEFAULT_START, DEFAULT_START), _hm(DEFAULT_END, DEFAULT_END)
    if end <= start:
        start, end = _hm(DEFAULT_START, DEFAULT_START), _hm(DEFAULT_END, DEFAULT_END)
    return start, end


def set_window(accounts_dir, realm, start, end):
    s, e = _hm(start, DEFAULT_START), _hm(end, DEFAULT_END)
    if e <= s:
        raise ValueError("签到窗口结束时间必须晚于开始时间")
    import wb_settings
    with wb_settings._lock:
        data = wb_settings.load(accounts_dir)
        windows = dict(data.get("checkin_windows") or {})
        windows[realm] = {"start": "%02d:%02d" % s, "end": "%02d:%02d" % e}
        data["checkin_windows"] = windows
        wb_settings.save(accounts_dir, data)
    return s, e


def low_credit_threshold(accounts_dir, realm):
    try:
        import wb_settings
        raw = (wb_settings.load(accounts_dir).get("low_credit_threshold") or {}).get(realm)
        val = float(raw)
        return max(0.0, val) if val == val else 0.0
    except (TypeError, ValueError, Exception):
        return 0.0


def set_low_credit_threshold(accounts_dir, realm, value):
    val = float(value)
    if val != val or val < 0:
        raise ValueError("低积分阈值必须是非负数")
    import wb_settings
    with wb_settings._lock:
        data = wb_settings.load(accounts_dir)
        raw = dict(data.get("low_credit_threshold") or {})
        raw[realm] = val
        data["low_credit_threshold"] = raw
        wb_settings.save(accounts_dir, data)
    return val


def _jitter_seconds(uid, date, jitter_minutes):
    """当日固定偏移（秒）；同账号同一天稳定，跨天变化。"""
    try:
        minutes = int(jitter_minutes or 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes <= 0:
        return 0
    digest = hashlib.sha256(
        ("%s|%s|jitter" % (uid, date.isoformat())).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % (minutes * 60 + 1)


def slot_for_date(uid, date, window, jitter_minutes=0):
    start, end = window
    begin = datetime.datetime.combine(date, datetime.time(start[0], start[1]), _BJ)
    finish = datetime.datetime.combine(date, datetime.time(end[0], end[1]), _BJ)
    span = max(1, int((finish - begin).total_seconds()))
    jitter = min(_jitter_seconds(uid, date, jitter_minutes), max(0, span - 1))
    digest = hashlib.sha256(("%s|%s" % (uid, date.isoformat())).encode("utf-8")).hexdigest()
    base_span = max(1, span - jitter)
    offset = min(span - 1, int(digest[:12], 16) % base_span + jitter)
    return begin.timestamp() + offset


def next_slot_after(uid, now, window, jitter_minutes=0):
    now = time.time() if now is None else float(now)
    day = datetime.datetime.fromtimestamp(now, _BJ).date()
    slot = slot_for_date(uid, day, window, jitter_minutes)
    if slot > now:
        return slot
    return slot_for_date(uid, day + datetime.timedelta(days=1), window, jitter_minutes)


def slot_today(uid, now, window, jitter_minutes=0):
    day = datetime.datetime.fromtimestamp(time.time() if now is None else float(now), _BJ).date()
    return slot_for_date(uid, day, window, jitter_minutes)


def initial_slot(uid, now, window, jitter_minutes=0):
    """首次排程：窗口内且今天随机时刻已过 → 立刻补签；否则排下一天。"""
    now = time.time() if now is None else float(now)
    start, end = window
    d = datetime.datetime.fromtimestamp(now, _BJ)
    begin = datetime.datetime.combine(d.date(), datetime.time(start[0], start[1]), _BJ).timestamp()
    finish = datetime.datetime.combine(d.date(), datetime.time(end[0], end[1]), _BJ).timestamp()
    if begin <= now < finish:
        return slot_today(uid, now, window, jitter_minutes)
    return next_slot_after(uid, now, window, jitter_minutes)


def tomorrow_slot(uid, now, window, jitter_minutes=0):
    day = datetime.datetime.fromtimestamp(time.time() if now is None else float(now), _BJ).date()
    return slot_for_date(uid, day + datetime.timedelta(days=1), window, jitter_minutes)


def is_midnight(ts):
    try:
        d = datetime.datetime.fromtimestamp(float(ts), _BJ)
        return d.hour == 0 and d.minute == 0
    except (TypeError, ValueError, OSError):
        return False
