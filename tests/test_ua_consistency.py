"""UA 一致性测试：登录（WebView2/Edge）与 DeepSeek API / 健康检查共用同一浏览器画像。"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from webai2api.health import DEFAULT_DEEPSEEK_UA, deepseek_headers

EDGE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)


def _account(profile: object = None, **extra: object) -> dict:
    acc = {
        "id": "acc_test",
        "auth_token": "tok",
        "device_id": "dev",
        "cookie": "",
    }
    if profile is not None:
        acc["profile"] = profile
    acc.update(extra)
    return acc


# ── health.deepseek_headers ──
def test_headers_use_profile_ua_and_platform() -> None:
    profile = json.dumps({"uid": "1", "ua": EDGE_UA, "platform": "Win32"})
    h = deepseek_headers(_account(profile))
    assert h["User-Agent"] == EDGE_UA
    assert h["x-device-model"] == "Win32"
    assert h["Authorization"] == "Bearer tok"
    assert h["x-device-id"] == "dev"


def test_headers_fallback_when_profile_missing() -> None:
    for profile in (None, "", "{}", "not-json", "[]", "null", 123):
        h = deepseek_headers(_account(profile))
        assert h["User-Agent"] == DEFAULT_DEEPSEEK_UA, profile
        assert h["x-device-model"] == "", profile


def test_headers_keep_profile_without_ua() -> None:
    h = deepseek_headers(_account(json.dumps({"uid": "1", "email": "a@b.c"})))
    assert h["User-Agent"] == DEFAULT_DEEPSEEK_UA
    assert h["x-device-model"] == ""


# ── deepseek_auth.get_browser_headers ──
def _auth_manager(config: object):
    from webai2api.adapters.deepseek.services.deepseek_auth import DeepSeekAuthManager

    return DeepSeekAuthManager(config=config, logger=SimpleNamespace())


def _fake_config(**kv: object) -> SimpleNamespace:
    base = {
        "cookie": "",
        "user_agent": "",
        "device_model": "",
        "auth_token": "tok",
        "device_id": "dev",
        "settings_token": "",
    }
    base.update(kv)
    return SimpleNamespace(**base)


def test_browser_headers_use_config_ua() -> None:
    mgr = _auth_manager(_fake_config(user_agent=EDGE_UA))
    assert mgr.get_browser_headers()["User-Agent"] == EDGE_UA


def test_browser_headers_fallback_without_attr() -> None:
    """config 没有 user_agent 字段（旧版 AppConfig）时回退 Firefox。"""
    mgr = _auth_manager(SimpleNamespace(cookie=""))
    assert mgr.get_browser_headers()["User-Agent"] == DEFAULT_DEEPSEEK_UA


def test_auth_headers_device_model() -> None:
    mgr = _auth_manager(_fake_config(user_agent=EDGE_UA, device_model="Win32"))
    h = mgr.get_auth_headers()
    assert h["User-Agent"] == EDGE_UA
    assert h["x-device-model"] == "Win32"

    mgr2 = _auth_manager(SimpleNamespace(
        cookie="", auth_token="tok", device_id="dev", settings_token=""))
    assert mgr2.get_auth_headers()["x-device-model"] == ""


# ── login_webview 抓取 JS 内含浏览器画像字段 ──
def test_login_js_reports_ua_and_platform() -> None:
    from webai2api.login_webview import DEEPSEEK_EXTRACT_JS

    assert "navigator.userAgent" in DEEPSEEK_EXTRACT_JS
    assert "navigator.platform" in DEEPSEEK_EXTRACT_JS


# ── UA Client Hints：Chromium 系 UA 必须带 sec-ch-ua* ──
def test_chromium_hints_for_edge_ua() -> None:
    from webai2api.ua_hints import chromium_ua_hints

    hints, platform = chromium_ua_hints(EDGE_UA)
    assert '"Microsoft Edge";v="131"' in hints
    assert '"Chromium";v="131"' in hints
    assert platform == '"Windows"'


def test_chromium_hints_none_for_firefox() -> None:
    from webai2api.ua_hints import chromium_ua_hints

    assert chromium_ua_hints(DEFAULT_DEEPSEEK_UA) is None
    assert chromium_ua_hints("") is None


def test_auth_headers_carry_client_hints_for_profile_ua() -> None:
    mgr = _auth_manager(_fake_config(user_agent=EDGE_UA))
    h = mgr.get_browser_headers()
    assert h["sec-ch-ua"].startswith('"Microsoft Edge"')
    assert h["sec-ch-ua-platform"] == '"Windows"'
    # Firefox UA 不伪造这些头
    mgr2 = _auth_manager(SimpleNamespace(cookie=""))
    assert "sec-ch-ua" not in mgr2.get_browser_headers()


def test_health_headers_carry_client_hints_for_profile_ua() -> None:
    profile = json.dumps({"ua": EDGE_UA, "platform": "Win32"})
    h = deepseek_headers(_account(profile))
    assert h["sec-ch-ua"].startswith('"Microsoft Edge"')
    h2 = deepseek_headers(_account(None))
    assert "sec-ch-ua" not in h2


# ── TLS 指纹与 UA 同家族 ──
def test_impersonate_follows_ua_family() -> None:
    from webai2api.adapters.deepseek.services import browser_transport

    assert browser_transport.impersonate_for(EDGE_UA) == "chrome"
    assert browser_transport.impersonate_for(DEFAULT_DEEPSEEK_UA) == browser_transport.FIREFOX_IMPERSONATE
    assert browser_transport.impersonate_for("") == browser_transport.DEFAULT_IMPERSONATE
