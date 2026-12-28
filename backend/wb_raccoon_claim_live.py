# -*- coding: utf-8 -*-
"""Persistent-profile, Cookie-authenticated daily-claim runner for Raccoon.

Compared with the mock-first browser adapter this launcher:
  * keeps a long-lived Chromium profile (device fingerprint persistence);
  * authenticates with the official xhx_token/raccoon_token cookies instead of
    intercepting fetch() — the page bootstraps its own IAM session;
  * drives the official Aliyun slider with a human-like trajectory and submits
    daily-claim from the captcha callback (port of Bring5/raccoon-checkin);
  * reuses the existing /raccoon/accounts/checkin probe for verification so the
    persisted account state stays the single source of truth.

Usage (own account only):
    python wb_raccoon_claim_live.py UID [--wait-human] [--headed]
        [--profile DIR] [--output FILE] [--force]
"""
import argparse
import hashlib
import json
import math
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import wb_raccoon as R  # noqa: E402
from wb_raccoon_claim_browser import BrowserSession  # noqa: E402

EXECUTABLE = os.environ.get("WB_RACCOON_BROWSER", "")
ORIGIN = "https://xiaohuanxiong.com"
DEFAULT_PROFILE = os.path.expanduser("~/.local/share/wb-raccoon-claim")

# Device shapes tried in order. Each one keeps its own profile directory so the
# browser cache, storage and fingerprint stay consistent within a profile.
PROFILES = (
    {
        "name": "android-webview",
        "user_agent": ("Mozilla/5.0 (Linux; Android 14; Pixel 8) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
                       "Chrome/131.0.0.0 Mobile Safari/537.36"),
        "viewport": {"width": 412, "height": 915},
        "is_mobile": True, "has_touch": True, "device_scale_factor": 2.75,
    },
    {
        "name": "iphone-safari",
        "user_agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
                       "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 "
                       "Mobile/15E148 Safari/604.1"),
        "viewport": {"width": 390, "height": 844},
        "is_mobile": True, "has_touch": True, "device_scale_factor": 3,
    },
    {
        "name": "chrome-desktop", "user_agent": "",
        "viewport": {"width": 1440, "height": 900},
        "is_mobile": False, "has_touch": False, "device_scale_factor": 1,
    },
)


def ensure_browser_profile(acct):
    """每号固定一份浏览器画像，写进账号文件；重登/重启都复用。"""
    with acct._lock:
        current = acct.auth.get("browser_profile")
        if isinstance(current, dict) and current.get("name"):
            return current
    digest = hashlib.sha256(("raccoon-browser|" + str(acct.uid)).encode("utf-8")).digest()
    shape = dict(PROFILES[digest[0] % len(PROFILES)])
    shape["viewport"] = dict(shape["viewport"])
    if shape["is_mobile"]:
        shape["viewport"]["width"] += digest[1] % 17
        shape["viewport"]["height"] += digest[2] % 23
    else:
        shape["viewport"]["width"] = 1280 + (digest[1] % 240)
        shape["viewport"]["height"] = 720 + (digest[2] % 160)
    shape["name"] = "%s-%s" % (shape["name"], digest[:6].hex())
    shape["seed"] = digest.hex()
    shape["hardware_concurrency"] = 4 + (digest[3] % 9)
    shape["device_memory"] = [4, 8, 16, 32][digest[4] % 4]
    with acct._lock:
        acct.auth["browser_profile"] = shape
        acct.auth = R.save_auth(acct.pool.accounts_dir, acct.auth)
    return shape


class ClaimPageTimeout(Exception):
    """官方页面没有在预算内出现领取结果，需要人工接管。"""


def load_account(accounts_dir, uid):
    cfg = R.load_config(accounts_dir)
    pool = R.pool_for(accounts_dir, trigger_auto=False)
    acct = pool.get(uid)
    if acct is None:
        raise RuntimeError("账号不在池中: %s" % uid)
    return cfg, acct


def account_token(acct):
    token = acct.access_token()
    if not token:
        raise RuntimeError("账号缺少 access_token")
    return token


def make_session(acct, profile_dir, headless, executable, profile=None,
                 home_path="/work/home"):
    """Start Chromium with the account's own proxy and persistent browser profile."""
    sync_playwright = __import__("playwright.sync_api",
                                 fromlist=["sync_playwright"]).sync_playwright
    shape = profile or PROFILES[0]
    dir_path = os.path.join(profile_dir, shape["name"])
    os.makedirs(dir_path, exist_ok=True)
    proxy = str(getattr(acct, "proxy", "") or "").strip()
    if proxy and not proxy.startswith(("http://", "https://", "socks4://", "socks5://")):
        raise ValueError("该账号的代理协议不受浏览器支持")
    pw = sync_playwright().start()
    try:
        kwargs = dict(
            locale="zh-CN", timezone_id="Asia/Shanghai",
            viewport=shape["viewport"], accept_downloads=False,
            args=["--window-size=1400,960", "--window-position=60,40",
                  "--disable-blink-features=AutomationControlled",
                  "--no-sandbox", "--disable-dev-shm-usage"],
        )
        if not proxy:
            # 容器的 HTTP(S)_PROXY 是访问 WorkBuddy 的 Clash 出口；同一条出口
            # 在阿里云滑块上会稳定返回 1000201 captcha_invalid，而
            # xiaohuanxiong.com 直连可用。只给浏览器进程一份去掉代理变量的
            # 环境，不改 os.environ，也不影响其它请求；账号级 proxy 仍优先。
            blocked = {"http_proxy", "https_proxy", "all_proxy"}
            kwargs["env"] = {key: value for key, value in os.environ.items()
                             if key.lower() not in blocked}
        if shape.get("user_agent"):
            kwargs.update(user_agent=shape["user_agent"],
                          is_mobile=shape["is_mobile"],
                          has_touch=shape["has_touch"],
                          device_scale_factor=shape["device_scale_factor"])
        proxy_cfg = {"server": proxy} if proxy else None
        if proxy_cfg:
            kwargs["proxy"] = proxy_cfg
        context = pw.chromium.launch_persistent_context(
            dir_path, headless=headless, executable_path=(executable or None), **kwargs)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            hw = int(shape.get("hardware_concurrency") or 0)
            mem = int(shape.get("device_memory") or 0)
            script = []
            if hw:
                script.append("Object.defineProperty(navigator,'hardwareConcurrency',{get:()=>%d});" % hw)
            if mem:
                script.append("Object.defineProperty(navigator,'deviceMemory',{get:()=>%d});" % mem)
            if script:
                context.add_init_script("".join(script))
        except Exception:
            pass
        try:
            context.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        except Exception:
            pass
        context.add_cookies([{
            "name": name, "value": account_token(acct),
            "domain": ".xiaohuanxiong.com", "path": "/",
            "secure": True, "sameSite": "Lax",
        } for name in ("xhx_token", "raccoon_token")])
        session = BrowserSession(page, context=context, browser=None)
        session._pw = pw
        session.keep_open = True
        session.goto(ORIGIN + home_path)
        _accept_work_agreement(page)
        return session
    except Exception:
        pw.stop()
        raise


def _accept_work_agreement(page):
    """首次登录可能先跳 ``/agreement``；确认后才会进入工作台。"""
    if "/agreement" not in str(getattr(page, "url", "") or ""):
        return False
    box = page.locator("input[type=checkbox]")
    if box.count():
        box.first.check()
    else:
        text = page.get_by_text("勾选代表您阅读并同意", exact=False)
        if text.count():
            text.first.click()
    page.get_by_role("button", name="登录", exact=True).first.click()
    page.wait_for_timeout(2500)
    return True


def identity(session, token=""):
    data = session.page.evaluate("""async (token) => {
      const r = await fetch('/api/web/auth/v1/user_info', {credentials: 'include',
        headers: token ? {Authorization: `Bearer ${token}`} : {}});
      const d = await r.json().catch(() => ({}));
      return {code: d.code, id: String(d.data?.id || d.data?.user_id || ''),
              name: d.data?.name || '', url: location.href};
    }""", token)
    return data


def claim_state(session, token=""):
    return session.page.evaluate("""async (token) => {
      const r = await fetch('/api/web/office/v3/setting_info', {credentials: 'include',
        headers: token ? {Authorization: `Bearer ${token}`} : {}});
      const d = await r.json().catch(() => ({}));
      const c = d.data?.daily_point_claim;
      return c && typeof c === 'object'
        ? {enabled: c.enabled === true, status: c.status || 'unknown', data: c}
        : {enabled: false, status: 'unknown', data: c || null};
    }""", token)


def prepare(session, token):
    return session.page.evaluate("""async (token) => {
      const r = await fetch('/api/web/points/v2/daily-claim/prepare', {
        method: 'POST', credentials: 'include',
        headers: {'Accept': 'application/json', 'Content-Type': 'application/json',
                  'Authorization': `Bearer ${token}`}, body: '{}'});
      const d = await r.json().catch(() => ({}));
      return {httpStatus: r.status, ...d};
    }""", token)


def click_account_card(session, name=""):
    """官方首页领取卡片在账号菜单内；点击头像区域的昵称/余额。"""
    page = session.page
    try:
        if name:
            target = page.get_by_text(name, exact=True).first
            if target.count():
                target.click(timeout=6000)
                return
    except Exception:
        pass
    # 退化：找余额数字按钮（例如 "9627 积分"）
    try:
        balance = page.get_by_text("积分", exact=False).first
        if balance.count():
            balance.click(timeout=6000)
    except Exception:
        pass


def attempt(session, acct, nickname=""):
    """一轮自动领取：prepare → 阿里云滑块 → 回调内 daily-claim。"""
    page = session.page
    try:
        page.bring_to_front()
    except Exception:
        pass
    page.wait_for_timeout(3500)
    token = account_token(acct)
    prepared = prepare(session, token)
    data = prepared.get("data") or {}
    result = {"prepare": {"code": prepared.get("code"),
                          "httpStatus": prepared.get("httpStatus"),
                          "message": prepared.get("message") or prepared.get("msg") or "",
                          "has_token": bool(data.get("claim_token"))}}
    if not data.get("claim_token"):
        result["claim"] = {"code": prepared.get("code"), "status": "not_attempted"}
        result["captchaVerified"] = False
        return result
    result.update(auto_claim(session, token, data["claim_token"]))
    return result


def _run_profile(uid, acct, profile_dir, executable, headless, shape, home_path,
                  force=False):
    """一个设备画像一轮：登录态校验 → 读状态 → 自动滑块领取 → 回读。"""
    token = account_token(acct)
    out = {"profile": shape["name"], "stage": "start"}
    session = make_session(acct, profile_dir, headless, executable, shape, home_path,
)
    try:
        info = identity(session, token)
        out["identity"] = {k: (v[:8] if k == "id" else v) for k, v in info.items()}
        if info.get("id") != uid:
            out["stage"] = "identity_mismatch"
            return out, session
        before = claim_state(session, token)
        out["before"] = before
        if before.get("status") == "claimed" and not force:
            out["stage"] = "already_claimed"
            return out, session
        if (before.get("status") != "claimable"
                and not (force and before.get("status") == "claimed")):
            out["stage"] = "not_claimable"
            return out, session
        try:
            out.update(attempt(session, acct, info.get("name") or ""))
        except ClaimPageTimeout:
            out["claim"] = {"code": 1000205, "status": "processing"}
        after = claim_state(session, token)
        out["after"] = after
        code = (out.get("claim") or {}).get("code")
        if after.get("status") == "claimed" and code != 1000204:
            out["stage"] = "claimed"
        elif code == 1000204:
            out["stage"] = "already_claimed"
        elif code == 1000205:
            out["stage"] = "processing"
        elif out.get("uncertain") or code == 0:
            out["stage"] = "unknown"
        elif code == 1000201:
            out["stage"] = "human_required"
        else:
            out["stage"] = "human_required"
        return out, session
    except Exception as exc:
        out.update(stage="error", error=str(exc)[:700])
        return out, session


def _close(session):
    try:
        session.keep_open = False
        session.close()
    except Exception:
        pass


def run(uid, accounts_dir, profile_dir, executable, headless, wait_human,
        output, home_path="/work/home", profiles=None, force=False):
    cfg, acct = load_account(accounts_dir, uid)
    result = {"target": uid, "stage": "start", "profile_dir": profile_dir,
              "attempts": []}
    if acct.cool_until and acct.cool_until > time.time():
        result.update(stage="cooldown", ok=False,
                      message="账号处于风控冷却期，未启动领取")
        _save(output, result)
        return result
    shapes = list(profiles) if profiles else list(PROFILES)
    # 每档最多 2 轮，顺序沿用 Bring5 实测成功的 android → iphone → desktop。
    plan = [shape for shape in shapes for _ in range(2)]
    account_profile_dir = os.path.join(profile_dir, str(uid))
    for shape in plan:
        attempt_out, session = _run_profile(
            uid, acct, account_profile_dir, executable, headless, shape, home_path,
            force=force,
            )
        result["attempts"].append(attempt_out)
        result["profile"] = shape["name"]
        stage = attempt_out.get("stage")
        if stage in ("claimed", "already_claimed"):
            result.update(stage=stage, ok=True,
                          claim=attempt_out.get("claim"),
                          captchaVerified=bool(attempt_out.get("captchaVerified")),
                          after=attempt_out.get("after") or attempt_out.get("before"))
            _close(session)
            _save(output, result)
            return result
        if stage in ("processing", "unknown"):
            result.update(stage=stage, ok=False,
                          claim=attempt_out.get("claim"),
                          captchaVerified=bool(attempt_out.get("captchaVerified")),
                          message=attempt_out.get("message") or "领取结果待核验，未重放",
                          after=attempt_out.get("after"))
            _close(session)
            _save(output, result)
            return result
        if stage == "human_required" and wait_human:
            result.update(stage="human_required", ok=False,
                          claim=attempt_out.get("claim"),
                          after=attempt_out.get("after"))
            _save(output, result)
            print("HUMAN_REQUIRED: 请在打开的浏览器中完成验证", flush=True)
            deadline = time.time() + 900
            while time.time() < deadline:
                time.sleep(5)
                after = claim_state(session, account_token(acct))
                if after.get("status") == "claimed":
                    result.update(stage="claimed", ok=True, after=after)
                    _save(output, result)
                    _close(session)
                    return result
            result["message"] = "等待人工验证超时"
            _close(session)
            _save(output, result)
            return result
        _close(session)
        time.sleep(random.uniform(1.0, 3.0))
    if any(a.get("stage") == "human_required" for a in result["attempts"]):
        result.update(stage="human_required", ok=False,
                      message="官方验证未通过，请在小浣熊客户端完成人机验证")
    else:
        result.update(stage="failed", ok=False, message="全部设备画像均未领到")
    _save(output, result)
    return result


def _save(path, result):
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uid")
    parser.add_argument("--accounts-dir", required=True)
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--executable", default=EXECUTABLE)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--wait-human", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="已领取时仍走一轮自动滑块（只读自检，不重复加分）")
    parser.add_argument("--output", default="")
    parser.add_argument("--home-path", default="/work/home")
    parser.add_argument("--profiles", default="",
                        help="逗号分隔的设备画像顺序，默认 android-webview,iphone-safari,chrome-desktop")
    args = parser.parse_args(argv)
    shapes = None
    if args.profiles:
        wanted = [p.strip() for p in args.profiles.split(",") if p.strip()]
        shapes = [p for p in PROFILES if p["name"] in wanted] or None
    result = run(args.uid, args.accounts_dir, args.profile, args.executable,
                 headless=not args.headed, wait_human=args.wait_human,
                 output=args.output, home_path=args.home_path, profiles=shapes,
                 force=args.force)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


# ---- Aliyun slider auto-claim helpers (whitelisted live path) ----
CAPTCHA_SCRIPT = "https://o.alicdn.com/captcha-frontend/aliyunCaptcha/AliyunCaptcha.js"
CAPTCHA_SCENE_ID = "1pkmy0x3"
CAPTCHA_PREFIX = "hk1r5l"
SUCCESS_CODES = (0, 1000204)


def _claim_code(state):
    value = state.get("claimCode") if isinstance(state, dict) else None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _jitter(rng, low, high):
    return low + (high - low) * rng.random()


def human_trajectory(start_x, start_y, end_x, rng=None):
    """Return Bring5's curved, variable-speed slider drag points (x, y, delay_ms)."""
    rng = rng or random
    distance = end_x - start_x
    controls = []

    def add_point(ratio, x, y, delay_ms):
        controls.append({
            "x": start_x + distance * ratio + x,
            "y": start_y + y,
            "delayMs": max(4.0, delay_ms),
        })

    def arc_phase(count, from_ratio, to_ratio, y_amplitude, flip,
                  pace_min, pace_max, drift=False):
        for index in range(1, count + 1):
            progress = index / count
            eased = (2 * progress * progress if progress < 0.5
                     else 1 - 2 * (1 - progress) ** 2)
            ratio = from_ratio + (to_ratio - from_ratio) * eased
            variance = _jitter(rng, 0.85, 1.35)
            arc = flip * y_amplitude * variance * math.sin(progress * math.pi)
            sway = (flip * y_amplitude * 0.4 * variance
                    * math.sin(progress * math.pi * 2.0))
            drift_y = ((0.85 if index % 2 else -0.55) * _jitter(rng, 0.5, 1.2)
                       if drift else 0.0)
            add_point(ratio, _jitter(rng, -0.6, 0.6),
                      arc + sway + drift_y + _jitter(rng, -0.3, 0.3),
                      _jitter(rng, pace_min, pace_max))

    for index in range(8):
        progress = (index + 1) / 8
        add_point(progress * 0.035, _jitter(rng, -0.8, 0.8),
                  math.sin(progress * math.pi) * 0.9 + _jitter(rng, -0.3, 0.3),
                  _jitter(rng, 14, 30))
    arc_phase(10, 0.035, 0.165, 2.4, -1, 10, 24, True)
    controls.append({
        "x": start_x + distance * 0.165 + _jitter(rng, -0.8, 0.8),
        "y": start_y + _jitter(rng, -0.9, 0.9),
        "delayMs": _jitter(rng, 85, 165),
    })
    arc_phase(16, 0.165, 0.545, 2.8, 1, 6, 18, True)
    arc_phase(16, 0.545, 0.9, 2.2, -1, 8, 22, True)
    arc_phase(12, 0.9, 0.982, 1.4, 1, 13, 30, False)
    add_point(0.992 + rng.random() * 0.012, _jitter(rng, -0.5, 0.5),
              _jitter(rng, -1.2, 1.2), _jitter(rng, 12, 22))
    add_point(1.028 + rng.random() * 0.012, _jitter(rng, -0.4, 0.4),
              _jitter(rng, -1.5, 1.5), _jitter(rng, 16, 30))
    controls.append({
        "x": end_x + distance * 0.007,
        "y": start_y + _jitter(rng, -0.9, 0.9),
        "delayMs": _jitter(rng, 24, 46),
    })
    arc_phase(8, 1.04, 1.0, 0.7, 1, 14, 28, False)
    add_point(1.0, _jitter(rng, -0.35, 0.35), _jitter(rng, -0.6, 0.6),
              _jitter(rng, 18, 36))
    return controls


def warm_up_mouse(page, count=6, rng=None):
    """Move the pointer around before touching the slider, like a real hand."""
    rng = rng or random
    viewport = page.viewport_size or {"width": 1280, "height": 720}
    for _ in range(count):
        page.mouse.move(
            _jitter(rng, 240, viewport["width"] - 120),
            _jitter(rng, 100, viewport["height"] - 100),
            steps=max(1, round(_jitter(rng, 8, 18))),
        )
        time.sleep(_jitter(rng, 0.04, 0.11))


def drag_slider(page, rng=None):
    """Drag the official Aliyun slider handle to the right end of its track."""
    rng = rng or random
    slider = page.locator("#aliyunCaptcha-sliding-slider")
    track = page.locator("#aliyunCaptcha-sliding-text-box")
    slider.wait_for(state="visible", timeout=10_000)
    slider_box = slider.bounding_box()
    track_box = track.bounding_box()
    if not slider_box or not track_box:
        raise RuntimeError("无法读取滑块几何信息")

    viewport = page.viewport_size or {"width": 1280, "height": 720}
    start_x = slider_box["x"] + slider_box["width"] / 2
    start_y = slider_box["y"] + slider_box["height"] / 2
    end_x = min(track_box["x"] + track_box["width"] + 8,
                viewport["width"] - 3)

    page.mouse.move(start_x - _jitter(rng, 34, 68),
                    start_y + _jitter(rng, 16, 34), steps=6)
    time.sleep(_jitter(rng, 0.05, 0.11))
    page.mouse.move(start_x - _jitter(rng, 14, 30),
                    start_y + _jitter(rng, 8, 20), steps=5)
    time.sleep(_jitter(rng, 0.045, 0.10))
    page.mouse.move(start_x, start_y, steps=4)
    time.sleep(_jitter(rng, 0.09, 0.19))
    page.mouse.down()
    try:
        time.sleep(_jitter(rng, 0.06, 0.13))
        for point in human_trajectory(start_x, start_y, end_x, rng):
            page.mouse.move(point["x"], point["y"])
            time.sleep(point["delayMs"] / 1000.0)
        time.sleep(_jitter(rng, 0.18, 0.32))
    finally:
        page.mouse.up()


_READ_STATE_JS = """() => {
  const state = window.__rc || {};
  const visible = (element) => Boolean(
    element && element.offsetWidth > 0 &&
    getComputedStyle(element).display !== "none" &&
    getComputedStyle(element).visibility !== "hidden"
  );
  const claim = state.claim || null;
  return {
    ready: state.ready === true,
    error: state.error || "",
    close: state.close || "",
    events: (state.events || []).slice(-40),
    claim,
    claimCode: claim ? Number((claim.payload || {}).code) : null,
    sliderVisible: visible(document.getElementById("aliyunCaptcha-sliding-slider")),
    refreshVisible: visible(document.getElementById("aliyunCaptcha-sliding-refresh")),
  };
}"""


def read_state(page):
    try:
        return page.evaluate(_READ_STATE_JS) or {}
    except Exception:
        return {}


def wait_for_state(page, timeout_ms=20_000, need_slider=False):
    """Wait for the SDK state; with need_slider keep waiting past traceless 1000201."""
    deadline = time.time() + timeout_ms / 1000.0
    last = {}
    while time.time() < deadline:
        last = read_state(page)
        code = _claim_code(last)
        if need_slider and last.get("sliderVisible"):
            return last
        if last.get("error") or last.get("close"):
            return last
        if last.get("claim"):
            if not need_slider or code in SUCCESS_CODES:
                return last
        time.sleep(0.12)
    return last


_INSTALL_BEFORE_JS = """() => {
  window.initAliyunCaptcha = undefined;
  window.AliyunCaptcha = undefined;
  window.AliyunCaptchaConfig = {region: "cn", prefix: CAPTCHA_PREFIX_VALUE};
  try { window.__rcCaptcha && window.__rcCaptcha.destroyCaptcha && window.__rcCaptcha.destroyCaptcha(); } catch (e) {}
  document.querySelectorAll("#aliyunCaptcha-window-popup, #aliyunCaptcha-mask").forEach((e) => e.remove());
  const oldHost = document.getElementById("rc-captcha-host");
  if (oldHost) oldHost.remove();
  window.__rc = {ready: false, error: "", close: "", claim: null, events: []};
}"""


_INSTALL_CAPTCHA_JS = """async ({accessToken, preparedToken, sceneId}) => {
  const state = window.__rc;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const push = (text) => {
    if (state.events.length < 80) state.events.push(String(text).slice(0, 240));
  };
  window.addEventListener("error", (event) => push("window.error " + (event.message || "")));
  window.addEventListener("unhandledrejection", (event) => push("unhandledrejection " + (event.reason || "")));
  try {
    const host = document.createElement("div");
    host.id = "rc-captcha-host";
    const button = document.createElement("button");
    button.id = "rc-captcha-button";
    button.type = "button";
    button.textContent = "安全验证";
    button.style.cssText = "position:fixed;left:12px;top:12px;z-index:2147483647;padding:8px 12px";
    host.append(button);
    document.body.append(host);

    const config = {
      SceneId: sceneId,
      mode: "popup",
      element: "#rc-captcha-host",
      button: "#rc-captcha-button",
      language: "cn",
      slideStyle: {width: 320, height: 40},
      rem: Math.min(1, (window.innerWidth - 32) / 320),
      getInstance(instance) {
        window.__rcCaptcha = instance;
        state.ready = Boolean(instance);
        push("getInstance");
      },
      async captchaVerifyCallback(param) {
        push("captchaVerifyCallback");
        try {
          const response = await fetch("/api/web/points/v2/daily-claim", {
            method: "POST",
            credentials: "include",
            headers: {
              Accept: "application/json",
              Authorization: "Bearer " + accessToken,
              "Content-Type": "application/json",
              "X-Raccoon-Language": "zh"
            },
            body: JSON.stringify({claim_token: preparedToken, captcha_param: param})
          });
          const payload = await response.json().catch(() => ({}));
          state.claim = {status: response.status, payload};
          const code = Number(payload && payload.code);
          return {
            captchaResult: code === 0 || code === 1000204 || code === 1000206,
            bizResult: code === 0
          };
        } catch (error) {
          state.error = String((error && error.message) || error).slice(0, 200);
          return {captchaResult: false, bizResult: false};
        }
      },
      onBizResultCallback(value) {
        state.business = value === true;
      },
      onError(value) {
        state.error = String((value && (value.message || value.msg)) || value || "验证码 SDK 错误").slice(0, 300);
        push("onError " + JSON.stringify(value || null).slice(0, 200));
      },
      onClose(value) {
        state.close = String(value || "closed").slice(0, 100);
      }
    };
    let ret;
    try {
      ret = window.initAliyunCaptcha(config);
    } catch (error) {
      state.error = "initAliyunCaptcha 抛出异常：" + String((error && error.message) || error).slice(0, 240);
      return {ready: false, error: state.error, events: state.events};
    }
    if (ret && typeof ret.then === "function") {
      try {
        await Promise.race([
          ret,
          sleep(12000).then(() => { throw new Error("init timeout"); })
        ]);
      } catch (error) {
        if (!state.error) state.error = String((error && error.message) || error).slice(0, 200);
      }
    }
    for (let i = 0; i < 24 && !state.ready && !state.error; i += 1) {
      await sleep(250);
    }
    return {ready: state.ready, error: state.error, events: state.events.slice(-20)};
  } catch (error) {
    state.error = String((error && error.message) || error).slice(0, 240);
    return {ready: false, error: state.error, events: state.events};
  }
}"""


def install_captcha(page, token, claim_token):
    """Load the official Aliyun SDK and register our claim callback."""
    before = _INSTALL_BEFORE_JS.replace("CAPTCHA_PREFIX_VALUE",
                                        '"%s"' % CAPTCHA_PREFIX)
    page.evaluate(before)
    try:
        page.add_script_tag(url=CAPTCHA_SCRIPT)
        page.wait_for_function("() => typeof window.initAliyunCaptcha === 'function'",
                               timeout=15_000)
    except Exception as exc:
        raise RuntimeError("验证码初始化失败：脚本未就绪 (%s)" % str(exc)[:200])
    return page.evaluate(_INSTALL_CAPTCHA_JS,
                         {"accessToken": token, "preparedToken": claim_token,
                          "sceneId": CAPTCHA_SCENE_ID})


def claim_summary(state):
    """Normalize the page-side claim response into the worker's summary shape."""
    claim = (state or {}).get("claim") or {}
    payload = claim.get("payload") or {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    try:
        code = int(payload.get("code"))
    except (TypeError, ValueError):
        code = None
    return {
        "httpStatus": claim.get("status") or 0,
        "code": code,
        "bizCode": payload.get("biz_code") or payload.get("bizCode"),
        "message": payload.get("message") or payload.get("msg") or "",
        "granted_points": data.get("granted_points"),
        "available_points": data.get("available_points"),
        "status": data.get("status"),
    }


def auto_claim(session, token, claim_token, timeout_ms=20_000):
    """One slider round: install captcha, drag, submit inside the SDK callback.

    Returns a dict with ``claim`` (summary or None), ``captchaVerified``,
    ``dragAttempts``, ``message`` and ``uncertain``. ``uncertain`` is true when
    a drag may have submitted a claim but no definite response was observed;
    callers must only re-read state and must not replay daily-claim.
    """
    page = session.page
    result = {"claim": None, "captchaVerified": False, "dragAttempts": 0,
              "message": "", "uncertain": False}
    try:
        init = install_captcha(page, token, claim_token)
        if not init.get("ready"):
            result["message"] = "验证码初始化失败：%s" % (
                init.get("error") or "未收到 getInstance")
            return result
        warm_up_mouse(page, 6)
        page.locator("#rc-captcha-button").click()
        state = wait_for_state(page, timeout_ms, need_slider=True)
        code = _claim_code(state)
        if state.get("claim") and code in SUCCESS_CODES:
            result["claim"] = claim_summary(state)
            result["captchaVerified"] = True
            return result
        if not state.get("sliderVisible"):
            result["message"] = ("未出现滑块：%s" %
                                 (state.get("error") or state.get("close") or "验证码窗口未加载"))
            return result
        time.sleep(_jitter(random, 0.9, 1.4))
        page.evaluate("() => { if (window.__rc) window.__rc.claim = null; }")

        for drag_attempt in range(1, 4):
            if drag_attempt > 1:
                refresh = page.locator("#aliyunCaptcha-sliding-refresh")
                try:
                    if not refresh.is_visible():
                        break
                    refresh.click()
                except Exception:
                    break
                time.sleep(_jitter(random, 0.5, 0.9))
            warm_up_mouse(page, 2)
            drag_slider(page)
            result["dragAttempts"] = drag_attempt
            state = wait_for_state(page, timeout_ms)
            if state.get("claim"):
                break
            if state.get("error"):
                break

        if state.get("claim"):
            summary = claim_summary(state)
            result["claim"] = summary
            code = summary.get("code")
            if code in SUCCESS_CODES:
                result["captchaVerified"] = True
                return result
            result["message"] = "领取失败：code=%s %s" % (code, summary.get("message") or "")
            if code not in (1000201, 1000202, 1000206):
                result["uncertain"] = True
            return result

        result["message"] = "滑块验证未通过：%s" % (state.get("error") or "未收到领取响应")
        result["uncertain"] = result["dragAttempts"] > 0
        return result
    except Exception as exc:
        result["message"] = "浏览器领取异常：%s" % str(exc)[:600]
        result["uncertain"] = result["dragAttempts"] > 0
        return result


if __name__ == "__main__":
    sys.exit(main())
