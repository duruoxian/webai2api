"""Targeted offline regressions for main's existing admin API schema."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import admin_api as api
from webai2api.store import Store

SECRET = "main-offline-sensitive-value"


@pytest.fixture
def admin_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "private-data"))
    store = Store(tmp_path / "private-data" / "accounts.db")
    registry = SimpleNamespace(
        model_catalog=lambda: [], refresh=lambda *a: None,
        cooldowns=lambda: {}, all_accounts=lambda: [],
    )
    manager = SimpleNamespace(state=lambda *_: {"status": "idle"})
    monkeypatch.setattr(api, "_network_status", lambda: {})
    app = FastAPI()
    app.include_router(api.create_admin_router(store, registry, manager, logging.getLogger("test.main.admin")))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
    yield store, registry, manager, client
    store.close()


def fail_with_secret(*args, **kwargs):
    raise RuntimeError(f"{SECRET} C:/private/path authorization=Bearer hidden")


def test_safe_account_never_returns_nested_profile_credentials(admin_env):
    store, _registry, _manager, client = admin_env
    store.add_account("deepseek", "x", {
        "auth_token": SECRET,
        "profile": {
            "ua": "Synthetic Browser",
            "nested": {"refresh_token": SECRET, "authorization": SECRET},
            "recording": {"request": {"body_template": SECRET}},
        },
    })
    response = client.get("/admin/api/state")
    assert response.status_code == 200
    assert SECRET not in response.text
    assert response.json()["accounts"][0]["profile"]["ua"] == "Synthetic Browser"


def test_admin_state_masks_key_without_changing_scope_or_models(admin_env):
    store, _registry, _manager, client = admin_env
    key = store.add_key("key", key=SECRET, accounts=["acc-only"], models=["ct-glm-5.3-flash"])
    response = client.get("/admin/api/state")
    assert response.status_code == 200
    assert SECRET not in response.text
    row = next(k for k in response.json()["keys"] if k["id"] == key["id"])
    assert row["key_masked"] is True
    assert row["accounts"] == ["acc-only"]
    assert row["models"] == ["ct-glm-5.3-flash"]
    assert "model_records" not in response.json()  # main retains its old model schema.


def test_reveal_is_local_no_store_and_explicit(admin_env):
    store, _registry, _manager, client = admin_env
    key = store.add_key("key", key=SECRET)
    response = client.post(f"/admin/api/keys/{key['id']}/reveal")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "key": SECRET}
    assert response.headers["cache-control"] == "no-store"
    remote = TestClient(client.app, base_url="http://127.0.0.1:8800", client=("192.0.2.7", 50000))
    response = remote.post(f"/admin/api/keys/{key['id']}/reveal")
    assert response.status_code == 403 and SECRET not in response.text
    response = client.post(f"/admin/api/keys/{key['id']}/reveal", headers={"Origin": "http://127.0.0.1:9999"})
    assert response.status_code == 403 and SECRET not in response.text


def test_opencode_write_failure_never_returns_secret_or_snippet(admin_env, monkeypatch):
    store, _registry, _manager, client = admin_env
    key = store.add_key("key", key=SECRET)
    monkeypatch.setattr(api, "_write_opencode_config", fail_with_secret)
    response = client.post(f"/admin/api/keys/{key['id']}/opencode/connect", json={"model": "deepseek-chat"})
    assert response.json()["ok"] is False
    assert SECRET not in response.text
    assert "snippet" not in response.json()


def test_opencode_remove_failure_never_returns_exception(admin_env, monkeypatch):
    _store, _registry, _manager, client = admin_env
    monkeypatch.setattr(api, "_remove_opencode_provider", fail_with_secret)
    response = client.post("/admin/api/keys/x/opencode/disconnect")
    assert response.json()["ok"] is False
    assert SECRET not in response.text


def test_model_save_failure_never_returns_exception_and_keeps_main_contract(admin_env, monkeypatch):
    from webai2api import models_config
    _store, _registry, _manager, client = admin_env
    monkeypatch.setattr(models_config, "save", fail_with_secret)
    response = client.post("/admin/api/models/config", json={"config": {"models": {"cantrust": ["ct-glm-5.3-flash"]}}})
    assert response.json()["ok"] is False
    assert SECRET not in response.text


def test_account_health_failure_never_returns_upstream_exception(admin_env, monkeypatch):
    from webai2api import health
    store, _registry, _manager, client = admin_env
    acc = store.add_account("cantrust", "ct", {"auth_token": "synthetic"})
    monkeypatch.setattr(health, "check_account", fail_with_secret)
    response = client.post(f"/admin/api/accounts/{acc['id']}/check")
    assert response.json()["ok"] is False
    assert SECRET not in response.text


def test_health_success_profile_is_sanitized_and_merged(admin_env, monkeypatch):
    from webai2api import health
    store, _registry, _manager, client = admin_env
    acc = store.add_account("deepseek", "x", {"auth_token": "synthetic", "profile": {"ua": "keep"}})
    monkeypatch.setattr(health, "check_account", lambda *_: ("ok", {"token": SECRET, "nickname": "safe"}, "", ""))
    response = client.post(f"/admin/api/accounts/{acc['id']}/check")
    assert response.json()["ok"] is True
    assert SECRET not in response.text
    assert json.loads(store.get_account(acc["id"])["profile"])["ua"] == "keep"


def test_account_proxy_credentials_are_hidden_without_changing_saved_proxy(admin_env):
    store, _registry, _manager, client = admin_env
    protected = f"http://offline-user:{SECRET}@127.0.0.1:8888"
    account = store.add_account("deepseek", "proxy", {"proxy": protected})
    row = client.get("/admin/api/state").json()["accounts"][0]
    assert row["proxy"] == "" and row["proxy_masked"] and row["has_proxy"]
    assert SECRET not in json.dumps(row)
    assert store.get_account(account["id"])["proxy"] == protected
    store.update_account(account["id"], proxy="http://127.0.0.1:8888")
    row = client.get("/admin/api/state").json()["accounts"][0]
    assert row["proxy"] == "http://127.0.0.1:8888" and not row["proxy_masked"]


def test_check_all_results_do_not_return_raw_error(admin_env):
    _store, _registry, _manager, client = admin_env
    client.app.state.health_monitor = SimpleNamespace(check_all=lambda: [
        {"id": "acc-synthetic", "status": "error", "health_kept": True, "error": SECRET},
    ])
    response = client.post("/admin/api/accounts/check-all")
    assert response.json()["ok"] is True
    assert SECRET not in response.text
    assert response.json()["results"][0]["health_kept"] is True


def test_session_errors_are_generic(admin_env):
    store, registry, _manager, client = admin_env
    acc = store.add_account("deepseek", "x", {})
    account_client = SimpleNamespace(account=acc, client=SimpleNamespace(list_upstream_sessions=fail_with_secret, purge_upstream_sessions=fail_with_secret))
    registry.pool_for_model = lambda *_: SimpleNamespace(available=lambda: [account_client])
    for response in (
        client.get("/admin/api/sessions", params={"provider": "deepseek"}),
        client.post("/admin/api/sessions/purge", params={"provider": "deepseek"}, json={"dry_run": True}),
    ):
        assert SECRET not in response.text
        assert response.json()["accounts"][0].get("error")
