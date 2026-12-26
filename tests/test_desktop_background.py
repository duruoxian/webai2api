"""Desktop tasks operate on an isolated database and stubbed services only."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import socket
import threading
import time
from types import SimpleNamespace
import urllib.error
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from webai2api import admin_api, app, health, qwen_relay
from webai2api.platform import secrets
from webai2api.providers import ProviderRegistry, set_provider_enabled
from webai2api.store import Store

LOG = logging.getLogger("desktop-background-test")


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    monkeypatch.setenv("WAPI_CATALOG_RULES_ENABLED", "0")
    monkeypatch.setenv("WAPI_AUTO_DISCOVER", "0")
    secrets.reset_cache()

    def reject(*args, **kwargs):
        pytest.fail("unexpected external activity")

    monkeypatch.setattr(socket, "create_connection", reject)
    monkeypatch.setattr(health, "_open_account", reject)
    monkeypatch.setattr(qwen_relay, "RelayManager", reject)
    monkeypatch.setattr(admin_api, "_network_status", reject)
    yield
    secrets.reset_cache()


@pytest.fixture
def desktop(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    registry = ProviderRegistry(store, LOG)
    service = app.build_app(store, registry, LOG)
    with TestClient(service, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)) as client:
        yield client, store, registry
    store.close()


def test_retention_rejects_invalid_values_before_writing(desktop, monkeypatch):
    client, store, registry = desktop
    refresh = Mock()
    monkeypatch.setattr(registry, "refresh", refresh)
    path = "/admin/api/settings"
    assert client.post(path, json={"usage_retain_days": 7}).json()["ok"]
    for value in (-1, "1.2", None, True, "9" * 18):
        body = {"usage_retain_days": value, "periodic_health_enabled": True}
        assert not client.post(path, json=body).json()["ok"]
        assert store.get_setting("usage_retain_days") == "7"
        assert not health.desktop_option_enabled(store, "periodic_health_enabled")
    refresh.assert_not_called()


def test_desktop_key_creation_and_disabled_reveal(desktop):
    client, store, registry = desktop
    assert not store.list_keys()
    created = client.post("/admin/api/keys", json={"name": "local-test"})
    assert created.headers["cache-control"] == "no-store"
    route = "/admin/api/keys/" + created.json()["key"]["id"]
    assert client.put(route, json={"enabled": False}).json()["ok"]
    result = client.post(route + "/reveal")
    assert result.status_code == 403 and "key" not in result.json()
    assert result.headers["cache-control"] == "no-store"


def test_desktop_options_default_off_and_persist_without_pool_rebuild(desktop, monkeypatch):
    client, store, registry = desktop
    refresh = Mock()
    monkeypatch.setattr(registry, "refresh", refresh)

    def settings():
        return client.get("/admin/api/state?include_network=false").json()["settings"]

    keys = ("periodic_health_enabled", "qwen_prewarm_enabled", "session_cleanup_enabled")
    assert all(settings()[key] == "false" for key in keys)
    monitor = health.HealthMonitor(store, LOG)
    client.app.state.health_monitor = monitor
    path = "/admin/api/settings"
    assert client.post(path, json={keys[0]: True, keys[1]: "on", keys[2]: True}).json()["ok"]
    assert monitor._wake.is_set()
    assert all(settings()[key] == "true" for key in keys)
    assert not client.post(path, json={keys[0]: False, keys[1]: {"invalid": 1}}).json()["ok"]
    assert monitor._enabled()
    assert client.post(path, json={keys[0]: "false"}).json()["ok"]
    assert not monitor._enabled() and settings()[keys[1]] == "true"
    refresh.assert_not_called()


@pytest.mark.parametrize("headless,setting,expected", [
    (False, None, False), (False, "false", False), (False, "true", True),
    (True, "false", True),
])
def test_session_cleanup_startup_policy(tmp_path, monkeypatch, headless, setting, expected):
    store = Store(tmp_path / "data" / "webai2api.db")
    try:
        if setting is not None:
            store.set_setting("session_cleanup_enabled", setting)
        registry = ProviderRegistry(store, LOG)
        service = app.build_app(store, registry, LOG, headless=headless,
                                internal_token="local-test" if headless else "")
        service.state.start_background = True
        monkeypatch.setattr(app, "start_usage_cleaner", Mock())
        monkeypatch.setattr(qwen_relay, "start_memory_guard", Mock(return_value=None))
        monkeypatch.setattr(app, "HealthMonitor", Mock())
        monkeypatch.setattr(registry, "all_accounts", Mock(return_value=[]))
        with TestClient(service):
            cleaners = [t for t in service.state.background_threads if t.name == "session-cleaner"]
            assert len(cleaners) == int(expected)
            assert all(t.is_alive() for t in cleaners)
        assert all(not t.is_alive() for t in cleaners)
        registry.all_accounts.assert_not_called()
    finally:
        store.close()


def test_state_diagnostics_are_optional_and_cached_per_service(desktop, monkeypatch):
    client, _, _ = desktop
    diagnostics = Mock(return_value={"system_proxy": True})
    monkeypatch.setattr(admin_api, "_network_status", diagnostics)
    assert client.get("/admin/api/state?include_network=false").json()["network"] == {}
    diagnostics.assert_not_called()
    for _ in range(2):
        assert client.get("/admin/api/state").json()["network"] == {"system_proxy": True}
    diagnostics.assert_called_once()


def test_login_ready_tracks_local_state_separately_from_health(desktop):
    from webai2api.credential_mode import profile_dir

    client, store, _ = desktop
    browser = store.add_account("yuanbao", "browser", {"profile": {"login": {"ok": True}}})
    signed = store.add_account("kimi", "signed", {"auth_token": "fixture"})
    store.update_account(signed["id"], health="expired")
    missing = store.add_account("kimi", "missing", {})

    def accounts():
        rows = client.get("/admin/api/state?include_network=false").json()["accounts"]
        return {a["id"]: a for a in rows}

    current = accounts()
    assert current[missing["id"]]["login_ready"] is False
    assert current[signed["id"]]["login_ready"] is True
    assert current[signed["id"]]["health"] == "expired"
    assert current[browser["id"]]["login_ready"] is False
    profile_dir(browser["id"]).mkdir(parents=True)
    assert accounts()[browser["id"]]["login_ready"] is True


@pytest.mark.parametrize("value", ["false", "true"])
def test_close_interrupts_disabled_or_startup_wait(value):
    reading = threading.Event()

    def setting(*_):
        reading.set()
        return value

    monitor = health.HealthMonitor(SimpleNamespace(get_setting=setting), LOG)
    monitor.start()
    try:
        assert reading.wait(2)
    finally:
        monitor.stop()
        monitor._thread.join(2)
    assert not monitor._thread.is_alive()


def test_automatic_checks_opt_in_and_respect_eligibility(desktop, monkeypatch):
    _, store, registry = desktop
    monitor = health.HealthMonitor(store, LOG)
    monitor.registry = registry
    rows = [store.add_account("kimi", str(i), {"auth_token": "fixture"}) for i in range(6)]
    store.update_account(rows[1]["id"], enabled=0)
    store.update_account(rows[2]["id"], health="expired")
    store.update_account(rows[3]["id"], checked_at=time.time())
    store.update_account(rows[4]["id"], health="keys_lost")
    store.add_account("qwen", "disabled", {"auth_token": "fixture"})
    store.add_account("yuanbao", "state-only", {})
    store.add_account("kimi", "placeholder", {})
    set_provider_enabled(store, "qwen", False)
    monkeypatch.setattr(registry, "cooldowns", lambda: {rows[5]["id"]: 120})
    checker = Mock(return_value=("ok", {}, "", ""))
    monkeypatch.setattr(health, "check_account", checker)
    assert monitor.check_all(only_stale=True) == []
    checker.assert_not_called()
    store.set_setting("periodic_health_enabled", "true")
    assert monitor.check_all(only_stale=True) == [{"id": rows[0]["id"], "status": "ok"}]
    assert checker.call_count == 1


@pytest.mark.parametrize("provider", ["unknown", "", "yuanbao"])
def test_no_fallback_to_unrelated_provider(provider):
    with pytest.raises(health.UnsupportedHealthCheck):
        health.check_account({"provider": provider})


@pytest.mark.parametrize("provider", ["kimi", "qwen"])
@pytest.mark.parametrize("code,reason", [(403, "challenge_required"), (429, "rate_limited"),
                                         (503, "upstream_server")])
def test_non_auth_check_does_not_refresh_or_clear_login(desktop, monkeypatch, provider, code, reason):
    client, store, _ = desktop
    row = store.add_account(provider, "sample", {"auth_token": "fixture"})
    store.set_account_health(row["id"], "ok")
    opened = Mock(side_effect=urllib.error.HTTPError("unused", code, "opaque", {}, None))
    monkeypatch.setattr(health, "_open_account", opened)
    refresh = Mock()
    monkeypatch.setattr(health, f"_{provider}_refresh", refresh)
    result = client.post(f"/admin/api/accounts/{row['id']}/check").json()
    assert not result["ok"] and result["health_kept"] and result["reason"] == reason
    assert "opaque" not in result["error"]
    assert store.get_account_metadata(row["id"])["health"] == "ok"
    opened.assert_called_once()
    refresh.assert_not_called()


def test_running_check_is_shared_and_later_jobs_stop_when_disabled(desktop, monkeypatch):
    _, store, _ = desktop
    store.set_setting("periodic_health_enabled", "true")
    for i in range(9):
        store.add_account("kimi", str(i), {"auth_token": "fixture"})
    monitor = health.HealthMonitor(store, LOG)
    started, finish = threading.Event(), threading.Event()
    running = []

    def check(account):
        running.append(account)
        if len(running) == 4:
            started.set()
        assert finish.wait(4)
        return "ok", {}, "", ""

    monkeypatch.setattr(health, "check_account", check)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(monitor.check_all, only_stale=True)
        try:
            assert started.wait(3)
            assert monitor.check_one(running[0], manual=True)["reason"] == "check_busy"
            store.set_setting("periodic_health_enabled", "false")
        finally:
            finish.set()
        assert len(pending.result(timeout=4)) == 4
    assert len(running) == 4


def test_prewarm_is_opt_in_and_ignores_disabled_or_expired_accounts(desktop, monkeypatch):
    _, store, _ = desktop
    selected = store.add_account("qwen", "selected", {"auth_token": "fixture"})
    bad = store.add_account("qwen", "expired", {"auth_token": "fixture"})
    store.update_account(bad["id"], health="expired")
    relay = Mock()
    monkeypatch.setattr(qwen_relay, "RelayManager", relay)
    stop = threading.Event()
    app._prewarm_relays(store, LOG, stop)
    store.set_setting("qwen_prewarm_enabled", "true")
    set_provider_enabled(store, "qwen", False)
    app._prewarm_relays(store, LOG, stop)
    relay.assert_not_called()
    set_provider_enabled(store, "qwen", True)
    app._prewarm_relays(store, LOG, stop)
    relay.assert_called_once_with(selected["id"], LOG)
    relay.return_value.ensure.assert_called_once_with(timeout=90, quiet=True, stop_event=stop)
