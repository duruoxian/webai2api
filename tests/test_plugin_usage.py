"""插件登录和用量的本地回归。所有账号和客户端均为合成数据。"""
from __future__ import annotations

import logging
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from webai2api import login as login_mod
from webai2api.app import build_app
from webai2api.platform import secrets as secrets_mod
from webai2api.providers import ProviderRegistry
from webai2api.store import Store


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    for key in ("WAPI_MASTER_KEY", "WAPI_MASTER_PASSPHRASE", "WAPI_INTERNAL_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    secrets_mod.reset_cache()
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a, **kw: None)
    store = Store(tmp_path / "test.db")
    logger = logging.getLogger("webai2api.test.plugin_usage")
    registry = ProviderRegistry(store, logger)
    monkeypatch.setattr(registry, "refresh", Mock())
    app = build_app(store, registry, logger, headless=True, internal_token="offline-test")
    client = TestClient(
        app, base_url="http://127.0.0.1:18321", client=("127.0.0.1", 50000),
        headers={"Authorization": "Bearer offline-test"},
    )
    try:
        yield store, registry, client
    finally:
        client.close()
        store.close()
        secrets_mod.reset_cache()


@pytest.mark.parametrize(("enabled", "health", "expected"), [
    (1, "", "unknown"),
    (1, "ok", "unknown"),
    (1, "unreachable", "unknown"),
    (0, "", "disabled"),
    (0, "expired", "expired"),
    (1, "keys_lost", "keys_lost"),
])
def test_usage_only_reports_explicit_local_status(plugin, monkeypatch, enabled, health, expected):
    store, registry, client = plugin
    aid = store.add_account("kimi", "local-only", {})["id"]
    store.update_account(aid, enabled=enabled, health=health)
    store.bump_stat(aid, time.strftime("%Y-%m-%d"), "requests", 4)
    # 单账号查询只读元数据，不能尝试打开凭据或初始化上游。
    monkeypatch.setattr(store, "get_account", Mock(side_effect=AssertionError))
    monkeypatch.setattr(store, "list_accounts", Mock(side_effect=AssertionError))
    response = client.get("/internal/usage", params={"account": aid})
    assert response.status_code == 200
    payload = response.json()["usage"]
    assert payload["account_status"] == expected
    assert payload["windows"][-1] == {"name": "今日请求", "display": "4 次", "aside": True}
    assert "删除" not in response.text
    if expected == "unknown":
        assert "error" not in payload
    if expected == "disabled":
        assert "登录" not in payload["error"]
    registry.refresh.assert_not_called()


def test_usage_keeps_missing_account_distinct_from_unauthorized(plugin):
    _, _, client = plugin
    url = "/internal/usage?account=acc-missing"
    assert client.get(url).status_code == 404
    assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_pool_does_not_tell_everyone_to_relogin_for_mixed_status(plugin):
    store, _, client = plugin
    aid = store.add_account("kimi", "expired", {})["id"]
    store.update_account(aid, enabled=0, health="expired")
    other = store.add_account("kimi", "disabled", {})["id"]
    store.update_account(other, enabled=0)

    def usage():
        return client.get("/internal/usage", params={"platform": "kimi"}).json()["usage"]

    mixed = usage()
    assert "account_status" not in mixed
    assert mixed["windows"][0]["display"] == "不可用"
    assert "均已过期" not in mixed["error"]
    store.update_account(other, enabled=1)
    assert "error" not in usage()
    for account in (aid, other):
        store.update_account(account, health="keys_lost")
    assert usage()["windows"][0]["display"] == "密钥失效"


@pytest.mark.parametrize(("enabled", "health"), [(0, ""), (0, "expired"), (1, "keys_lost")])
def test_stale_success_is_not_a_new_login(plugin, enabled, health):
    store, registry, client = plugin
    aid = store.add_account("kimi", "stale", {"auth_token": "synthetic"})["id"]
    login_mod.write_state(aid, "success")
    store.update_account(aid, enabled=enabled, health=health)
    assert client.get("/internal/login/pending/kimi").json()["account_id"] == ""
    assert client.post(f"/internal/login/claim/{aid}").status_code == 409
    assert not login_mod.state_path(aid).with_suffix(".claimed").exists()
    assert store.get_account_metadata(aid)["enabled"] == enabled
    registry.refresh.assert_not_called()


@pytest.mark.parametrize("platform", ["kimi", "deepseek"])
@pytest.mark.parametrize("via_pending", [True, False])
def test_plugin_login_invalidates_only_affected_pool_before_returning(
    plugin, monkeypatch, platform, via_pending,
):
    store, registry, client = plugin
    pool = getattr(registry, platform)
    if platform == "kimi":
        monkeypatch.setattr(pool, "_build_config", lambda *a: SimpleNamespace())
        monkeypatch.setattr(pool, "_client_factory", lambda *a: SimpleNamespace())
    else:
        from webai2api.adapters.deepseek import pool as ds
        monkeypatch.setattr(ds, "build_config", lambda *a: SimpleNamespace())
        monkeypatch.setattr(ds, "DeepSeekWebClient", lambda **kw: SimpleNamespace())
    other = store.add_account(platform, "cooling", {})["id"]
    cached = pool.pick_by_id(other)
    cached.cooldown_until = time.time() + 3600
    cached.rate_hits = 3
    registry.qwen._last_sync = 123
    # 模拟缓存读完之后，助手才写入成功。下一次查找不应等 5 秒。
    aid = store.add_account(platform, "done", {"auth_token": "synthetic"})["id"]
    login_mod.write_state(aid, "success")
    assert pool.pick_by_id(aid) is None
    if via_pending:
        response = client.get(f"/internal/login/pending/{platform}")
    else:
        status = client.get(f"/internal/login/status/{aid}")
        assert status.json()["state"]["status"] == "success"
        response = client.post(f"/internal/login/claim/{aid}")
    assert response.json() == {"ok": True, "account_id": aid}
    assert pool.pick_by_id(aid) is not None
    assert pool.pick_by_id(other) is cached
    assert cached.cooldown_until > time.time()
    assert cached.rate_hits == 3
    assert registry.qwen._last_sync == 123
    registry.refresh.assert_not_called()


def test_incremental_sync_closes_only_disabled_client(plugin, monkeypatch):
    store, registry, _ = plugin
    pool = registry.kimi
    monkeypatch.setattr(pool, "_build_config", lambda *a: SimpleNamespace())
    monkeypatch.setattr(pool, "_client_factory", lambda *a: SimpleNamespace(close=Mock()))
    disabled = store.add_account("kimi", "disabled", {})["id"]
    active = store.add_account("kimi", "active", {})["id"]
    removed = pool.pick_by_id(disabled)
    retained = pool.pick_by_id(active)
    lease = retained.try_lease("in-flight")
    assert lease is not None
    store.update_account(disabled, enabled=0)
    registry.invalidate_accounts("kimi")
    removed.client.close.assert_not_called()
    assert pool.pick_by_id(disabled) is None
    removed.client.close.assert_called_once_with()
    assert pool.pick_by_id(active) is retained
    assert retained.lease() is lease
    retained.client.close.assert_not_called()
    lease.release()


def test_pending_recovers_only_the_current_login_and_never_an_old_success(plugin):
    store, _, client = plugin
    previous, target, newest = [
        store.add_account("kimi", name, {"auth_token": "test-only"})["id"]
        for name in ("previous", "target", "newest")
    ]
    for aid, age in ((previous, 3600), (target, 20), (newest, 5)):
        login_mod.write_state(aid, "success")
        when = time.time() - age
        os.utime(login_mod.state_path(aid), (when, when))
    url = "/internal/login/pending/kimi"
    assert client.get(url, params={"session": "../invalid"}).status_code == 400
    assert client.get("/internal/login/pending/qwen", params={"session": target}).json()["account_id"] == ""
    assert client.get(url, params={"session": target}).json()["account_id"] == target
    assert client.get(url, params={"session": target}).json()["account_id"] == ""
    assert client.get(url).json()["account_id"] == newest
    assert client.get(url).json()["account_id"] == ""
    assert not login_mod.state_path(previous).with_suffix(".claimed").exists()
