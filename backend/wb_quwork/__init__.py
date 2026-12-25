# -*- coding: utf-8 -*-
"""QuWork（QuWork Chat 网页版）第五出口 —— realm="quwork"（facade）。

结构评审 Step 3+4 后按能力拆为子模块：
  transport  上游 HTTP 基址/headers/opener/_api_call/token 续期
  accounts   配置/凭据/账号池/选号/代理槽/余额/token/管理视图与导入
  rewards    积分、每日签到、probe、run_due_checkins、keepalive
  chat       模型目录、请求体/思考开关、QuWorkStream、open_chat
  login      手机号/微信扫码登录、桌面端登录态扫描与导入
  admin      /quwork/* 面板接口声明式路由表
  errors     QuWorkError 异常层级

本文件只做 re-export：保持旧 `import wb_quwork` 的全部公开/测试符号、
同一份状态对象（_POOLS/_WECHAT_LOGINS/_OPENER_CACHE 等）与 monkeypatch 入口。
"""

import base64
import copy
import hashlib
import json
import os
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib

from .errors import (
    QuWorkAuthError, QuWorkBadRequest, QuWorkBusy, QuWorkConflict, QuWorkError,
    QuWorkNotFound, QuWorkUnavailable, QuWorkUpstreamError,
)
from .transport import (
    ACCOUNT_BASE, CHAT_PATH, DAILY_BASE, DAILY_FALLBACK_BASE, LATEST_TOKEN_PATH, LLM_BASE,
    REFRESH_PATH, SELF_PATH, USAGE_LOG_PATH, WEB_ENV, WEB_USER_AGENT, WEB_VERSION, _DIRECT_OPENER,
    _OPENER_CACHE, _OPENER_LOCK, _api_call, _expiry_ms, _http_error_text, _jwt_expiry_ms,
    _jwt_payload, _jwt_uid, _open_url, _opener, _web_headers, fetch_latest_token,
    fetch_self, fetch_usage_log, refresh_access_token,
)
from .accounts import (
    DEFAULTS, FALLBACK_TOKEN_TTL_MS, MAX_TOKEN_LENGTH, NAME, QuWorkAccount, QuWorkPool,
    REALM, REFRESH_WINDOW_SECONDS, _LOCK, _POOLS, _POOLS_LOCK, _apply_user_data,
    _atomic_write, _beijing_today, _credit_usd, _first_text, _mask_token,
    _normalize_config, _parse_import_item, _point_value, _positive_float, _positive_int,
    _safe_uid_filename, _sanitize_auth_doc, _set_credit, _strip_bearer, _token_fingerprint,
    account_count, accounts_path, apply_proxy_slots, configured, configured_config,
    credit_detail, delete_auth, drop_missing_proxy_bindings, ensure_access_token,
    ensure_llm_token, fetch_balance, fetch_usage, health, import_credentials, invalidate_pool,
    load_auths, load_config, masked_config, overview, parse_credit, pool_for,
    refresh_credits, save_auth, save_config, set_proxy_slot, test, test_account,
)
from .rewards import (
    CHECKIN_FALLBACK_SECONDS, CHECKIN_MIN_SECONDS, CHECKIN_SLACK_SECONDS,
    REWARD_CLAIM_PATH, REWARD_STATUS_PATH, _checkin_delay, _daily_call, _error_result,
    _fetch_daily_status, _record_checkin_activity, _status_result, _wanted_uids, checkin,
    checkin_account, keepalive, probe, probe_account, run_due_checkins,
)
from .chat import (
    DEFAULT_MODEL, MODELS_PATH, MODEL_IDS, MODEL_SPECS, QuWorkStream, _MODEL_BY_LOWER,
    _client_chat_once, _format_model_entry, _is_auth_error, _raise_http, _thinking_fields,
    build_chat_body, invalidate_models, invalidate_overview, model_entries, models_meta,
    open_chat, refresh_models,
)
from .login import (
    LOGIN_CHANNEL_ID, LOGIN_PHONE_PATH, LOGIN_PHONE_PLATFORM, LOGIN_POLL_TIMEOUT_SECONDS,
    LOGIN_SEND_CODE_PATH, LOGIN_WECHAT_APP_ID, LOGIN_WECHAT_AUTH_URL,
    LOGIN_WECHAT_EXCHANGE_PATH, LOGIN_WECHAT_LONGPOLL_URL, LOGIN_WECHAT_QRCODE_URL,
    LOGIN_WECHAT_REDIRECT_URI, LOGIN_WECHAT_TTL_SECONDS, _WECHAT_ERROR_TEXT,
    _WECHAT_LOGINS, _WECHAT_LOGINS_LOCK, _WeChatNoRedirect, _complete_login_account,
    _desktop_default_paths, _find_json_field, _login_api_post, _login_auth_doc,
    _login_code, _login_data, _login_phone, _login_request_json, _purge_wechat_logins,
    _read_credentials_yaml, _read_desktop_sqlite, _wechat_authorize_uuid,
    _wechat_callback_values, _wechat_exchange_code, _wechat_login_public,
    _wechat_long_poll, _wechat_relay_location, _wechat_session, candidate_looks_like_token,
    desktop_import, desktop_scan, phone_login, send_login_code, wechat_login_cancel,
    wechat_login_poll, wechat_login_start,
)

# 管理面 HTTP 适配/路由表在 admin.py；导入放在文件末尾，确保 facade 的
# 业务符号已全部定义，兼容 `from wb_quwork import handle_admin`。
from .admin import handle_admin  # noqa: E402,F401
