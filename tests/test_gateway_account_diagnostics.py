"""Offline no-account diagnostics for the plugin's two gateway protocols."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import gateway as gw, models_config


@pytest.fixture(params=["/v1/chat/completions", "/v1/messages"])
def diagnose(request, monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    cfg = models_config._normalize({})
    monkeypatch.setattr(models_config, "load", lambda *a, **kw: cfg)

    def post(*, rows=(), cooling=(), allowed=(), pinned="", busy=(), pool=None):
        # Expose unrelated rows deliberately, as an older aggregate registry can.
        key = {"id": "test", "enabled": 1, "accounts": allowed}
        store = SimpleNamespace(find_key=lambda _: key, list_accounts=lambda _: rows)
        clients = [SimpleNamespace(account={"id": aid, "provider": provider},
                                   last_failure_reason=reason)
                   for aid, provider, reason, _ in cooling]
        registry = SimpleNamespace(
            pick=lambda *a, **kw: None, disabled_providers=lambda: [],
            cooldowns=lambda: {aid: seconds for aid, _, _, seconds in cooling},
            available=lambda: clients,
            all_busy=lambda scope: bool(busy) and bool(set(busy) & (scope or set(busy))),
        )
        if pool is not None:
            registry.pool_for_model = pool
        app = FastAPI()
        app.state.headless = True
        app.include_router(gw.create_gateway_router(store, registry, logging.getLogger("offline")))
        headers = {"Authorization": "Bearer offline"}
        if pinned:
            headers["x-account-id"] = pinned
        with TestClient(app) as client:
            return client.post(request.param, headers=headers, json={
                "model": "hy4-flash", "messages": [{"role": "user", "content": "offline"}],
            })
    return post


@pytest.mark.parametrize("scope", [
    {"pinned": "target"}, {"allowed": ["target"]},
    {"pinned": "target", "allowed": ["target", "other"]},
])
def test_other_account_states_cannot_expire_bound_login(diagnose, scope):
    r = diagnose(**scope,
                 cooling=[("other", "yuanbao", "upstream_auth", 500),
                          ("another", "kimi", "rate_limited", 3600)],
                 rows=[{"id": "other", "provider": "yuanbao", "health": "expired"}])
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "no_account_available"
    assert "登录" not in r.text


def test_another_provider_does_not_set_failure_or_wait(diagnose):
    r = diagnose(cooling=[("other", "kimi", "upstream_auth", 500)],
                 rows=[{"id": "other", "provider": "kimi", "health": "expired"}])
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "no_account_available"


def test_cooling_time_is_scoped(diagnose):
    r = diagnose(pinned="target", cooling=[("target", "yuanbao", "rate_limited", 51),
                                          ("other", "yuanbao", "upstream_auth", 480),
                                          ("another", "kimi", "rate_limited", 3600)])
    assert r.status_code == 429
    assert r.headers["X-Webai-Reason"] == "pool_cooling"
    assert r.headers["Retry-After"] == "51"
    assert "51 秒" in r.json()["error"]["message"]


def test_wait_does_not_round_down_to_whole_minutes(diagnose):
    r = diagnose(cooling=[("target", "yuanbao", "rate_limited", 119)])
    assert r.status_code == 429 and r.headers["retry-after"] == "119"
    assert "119 秒" in r.json()["error"]["message"]


@pytest.mark.parametrize("enabled", [0, 1])
def test_disabled_or_unconfigured_is_not_expired(diagnose, enabled):
    r = diagnose(rows=[{"id": "target", "provider": "yuanbao", "enabled": enabled}])
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "no_account_available"
    assert "登录" not in r.text


def test_ban_is_not_expiry(diagnose):
    r = diagnose(cooling=[("target", "yuanbao", "account_banned", 500)])
    assert r.status_code == 502
    assert r.headers["X-Webai-Reason"] == "account_banned"
    assert "登录" not in r.text


@pytest.mark.parametrize("expired", [True, False])
def test_in_scope_auth_failure_is_still_reported(diagnose, expired):
    rows = [{"id": "target", "provider": "yuanbao", "health": "expired", "enabled": 0},
            {"id": "other", "provider": "yuanbao", "enabled": 1}]
    cooling = [("other", "yuanbao", "rate_limited", 480)]
    if not expired:
        rows[0].update(health="ok", enabled=1)
        cooling.append(("target", "yuanbao", "upstream_auth", 500))
    r = diagnose(rows=rows, cooling=cooling, allowed=["target"])
    assert r.status_code == 401
    assert r.headers["X-Webai-Reason"] == "account_unavailable"
    assert "重新登录" in r.json()["error"]["message"]


def test_busy_check_uses_explicit_binding(diagnose):
    r = diagnose(pinned="target", allowed=["other", "target"], busy=["other"])
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "no_account_available"


def test_model_pool_takes_precedence_over_aggregate_registry(diagnose):
    pool = SimpleNamespace(provider="yuanbao", cooldowns=lambda: {})
    r = diagnose(pool=lambda _: pool, cooling=[("old", "yuanbao", "upstream_auth", 500)])
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "no_account_available"


def test_disabled_provider_still_has_its_own_diagnostic(diagnose):
    def disabled(_):
        raise gw.ProviderDisabledError("yuanbao")

    r = diagnose(pool=disabled, cooling=[("old", "yuanbao", "upstream_auth", 500)])
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "provider_disabled"
