"""Account state never exposes proxy authentication; editing can retain it."""
import json

import pytest

from webai2api.admin_api import _safe_account


def account(proxy):
    return {
        "id": "acc-proxy", "provider": "qwen", "name": "proxy account",
        "enabled": True, "note": "", "created_at": 1, "updated_at": 1,
        "profile": "{}", "proxy": proxy, "egress": "custom",
    }


@pytest.mark.parametrize("scheme", ["http", "socks5"])
def test_authenticated_proxy_is_omitted_from_account_state(scheme):
    safe = _safe_account(account(f"{scheme}://proxy-user:proxy-password@127.0.0.1:99"))
    assert safe["proxy"] == ""
    assert safe["has_proxy"] is True and safe["proxy_masked"] is True
    assert "proxy-user" not in json.dumps(safe)
    assert "proxy-password" not in json.dumps(safe)


def test_non_secret_proxy_keeps_its_editable_address():
    safe = _safe_account(account("http://127.0.0.1:99"))
    assert safe["proxy"] == "http://127.0.0.1:99"
    assert safe["has_proxy"] is True and safe["proxy_masked"] is False


def test_empty_proxy_does_not_claim_saved_credentials():
    safe = _safe_account(account(""))
    assert safe["proxy"] == ""
    assert safe["has_proxy"] is False and safe["proxy_masked"] is False
