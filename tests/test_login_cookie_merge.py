"""登录 cookie 合并：document.cookie 缺 HttpOnly，必须从 WebView2 补齐。"""
from __future__ import annotations

from webai2api.login_webview import merged_cookie_header


class FakeWindow:
    def __init__(self, cookies, fail: bool = False) -> None:
        self._cookies = cookies
        self._fail = fail

    def get_cookies(self):
        if self._fail:
            raise RuntimeError("boom")
        return self._cookies


def test_seed_wins_and_httponly_cookies_are_filled() -> None:
    w = FakeWindow([
        {"name": "smidV2", "value": "old", "domain": ".deepseek.com"},
        {"name": "aws-waf-token", "value": "waf", "domain": ".deepseek.com"},
        {"name": "other", "value": "x", "domain": ".example.com"},
    ])
    out = merged_cookie_header(w, "deepseek", "smidV2=new; ds=1")
    assert "smidV2=new" in out and "smidV2=old" not in out
    assert "aws-waf-token=waf" in out
    assert "other=x" not in out


def test_get_cookies_failure_falls_back_to_seed() -> None:
    w = FakeWindow([], fail=True)
    assert merged_cookie_header(w, "deepseek", "a=1") == "a=1"


def test_object_style_cookies_supported() -> None:
    class C:
        name = "aws-waf-token"
        value = "w"
        domain = ".deepseek.com"

    assert "aws-waf-token=w" in merged_cookie_header(FakeWindow([C()]), "deepseek", "")
