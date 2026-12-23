"""Offline main-only account lifecycle and login-result regressions.

All account data, process handles and relay calls are synthetic. No login runs.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import login as lm
from webai2api import login_webview as lw
from webai2api.internal_api import create_internal_router
from webai2api.store import Store

TOKEN = "main-offline-internal-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def account_env(tmp_path, monkeypatch):
    root = tmp_path / "private-data"
    root.mkdir()
    monkeypatch.setenv("WAPI_DATA_DIR", str(root))
    monkeypatch.setattr(lm, "user_data_dir", lambda: root)
    monkeypatch.setattr(lw, "user_data_dir", lambda: root)
    relay = ModuleType("webai2api.relay_control")
    relay.stop_relay = lambda *args, **kwargs: True
    monkeypatch.setitem(sys.modules, "webai2api.relay_control", relay)
    store = Store(root / "webai2api.db")
    registry = SimpleNamespace(refresh=lambda *args: None)
    manager = lm.LoginManager(store, registry, logging.getLogger("test.main.account"))
    monkeypatch.setattr(manager, "_kill_leftover_browsers", lambda *args: None)
    app = FastAPI()
    app.include_router(create_internal_router(store, registry, manager, manager.logger, TOKEN))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
    yield root, store, manager, client, relay
    store.close()


def test_claim_is_explicit_idempotent_and_secret_free(account_env):
    _root, store, manager, client, _relay = account_env
    acc = store.add_account("deepseek", "synthetic", {"auth_token": "offline-secret"})
    lm.write_state(acc["id"], "success", "done")
    assert manager.is_pending(acc["id"])
    response = client.post(f"/internal/login/claim/{acc['id']}", headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "account_id": acc["id"]}
    assert "offline-secret" not in response.text
    assert not manager.is_pending(acc["id"])
    assert client.post(f"/internal/login/claim/{acc['id']}", headers=AUTH).status_code == 200


def test_claim_rejects_copied_cross_account_success(account_env):
    _root, store, _manager, client, _relay = account_env
    a = store.add_account("deepseek", "a", {"auth_token": "a-secret"})
    b = store.add_account("kimi", "b", {"auth_token": "b-secret"})
    lm.write_state(a["id"], "success")
    lm.state_path(b["id"]).write_bytes(lm.state_path(a["id"]).read_bytes())
    response = client.post(f"/internal/login/claim/{b['id']}", headers=AUTH)
    assert response.status_code == 409
    assert not lm.state_path(b["id"]).with_suffix(".claimed").exists()


def test_claim_and_pending_reject_expired_result(account_env):
    _root, store, manager, client, _relay = account_env
    acc = store.add_account("deepseek", "old", {"auth_token": "old-secret"})
    lm.write_state(acc["id"], "success")
    path = lm.state_path(acc["id"])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["updated_at"] = time.time() - 3600
    path.write_text(json.dumps(data), encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))
    assert not manager.is_pending(acc["id"])
    assert manager.pending("deepseek") == ""
    assert client.post(f"/internal/login/claim/{acc['id']}", headers=AUTH).status_code == 409
    assert store.get_account(acc["id"]) is not None


def test_pending_consumes_once_and_never_crosses_provider(account_env):
    _root, store, manager, _client, _relay = account_env
    acc = store.add_account("cantrust", "ct", {"auth_token": "ct-offline"})
    lm.write_state(acc["id"], "success")
    assert manager.pending("deepseek") == ""
    assert manager.pending("cantrust") == acc["id"]
    assert manager.pending("cantrust") == ""


def test_internal_accounts_protect_pending_login(account_env):
    _root, store, _manager, client, _relay = account_env
    acc = store.add_account("deepseek", "opening", {})
    lm.write_state(acc["id"], "opening")
    rows = client.get("/internal/accounts", headers=AUTH).json()["accounts"]
    assert next(row for row in rows if row["id"] == acc["id"])["login_pending"] is True


def test_stale_waiting_placeholder_is_not_permanently_pending(account_env):
    _root, store, manager, _client, _relay = account_env
    acc = store.add_account("deepseek", "stale", {})
    lm.write_state(acc["id"], "waiting")
    path = lm.state_path(acc["id"])
    old = time.time() - 3600
    data = json.loads(path.read_text(encoding="utf-8"))
    data["updated_at"] = old
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, (old, old))
    assert not manager.is_pending(acc["id"])


def test_internal_even_valid_token_rejects_non_loopback(account_env):
    _root, _store, _manager, client, _relay = account_env
    remote = TestClient(client.app, base_url="http://127.0.0.1:8800", client=("192.0.2.5", 50000))
    assert remote.get("/internal/accounts", headers=AUTH).status_code in (401, 403)


@pytest.mark.parametrize("identifier", ["../escape", "_session", "CON", "acc\n"])
def test_invalid_account_ids_never_touch_login_or_cleanup(account_env, identifier):
    _root, _store, manager, _client, _relay = account_env
    assert not lm.valid_account_id(identifier)
    assert manager.start(identifier)["ok"] is False
    assert manager.cancel(identifier)["ok"] is False
    assert manager.delete_account(identifier)["ok"] is False


class Alive:
    pid = 7654321

    def poll(self):
        return None


def test_start_refuses_live_helper_even_after_success(account_env, monkeypatch):
    _root, store, manager, _client, _relay = account_env
    acc = store.add_account("deepseek", "x", {})
    manager._procs[acc["id"]] = Alive()
    lm.write_state(acc["id"], "success")
    monkeypatch.setattr(lm.subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn"))
    assert manager.start(acc["id"])["ok"] is False


def test_start_fails_closed_when_relay_exit_is_unconfirmed(account_env, monkeypatch):
    _root, store, manager, _client, relay = account_env
    acc = store.add_account("qwen", "q", {})
    relay.stop_relay = lambda *a, **k: False
    # Old main imports qwen_relay directly; keep that call synthetic too.
    from webai2api import qwen_relay
    monkeypatch.setattr(qwen_relay, "stop_relay", lambda *a, **k: False)
    monkeypatch.setattr(lm.subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn"))
    assert manager.start(acc["id"])["ok"] is False


def test_start_failure_never_returns_raw_process_exception(account_env, monkeypatch):
    _root, store, manager, _client, _relay = account_env
    acc = store.add_account("deepseek", "x", {})

    def fail(*args, **kwargs):
        raise OSError("offline-process-secret C:/private/account")

    monkeypatch.setattr(lm.subprocess, "Popen", fail)
    result = manager.start(acc["id"])
    assert result["ok"] is False
    assert "offline-process-secret" not in json.dumps(result)
    assert "offline-process-secret" not in json.dumps(manager.state(acc["id"]))


def test_cancel_does_not_delete_existing_device_or_refresh_only_account(account_env):
    _root, store, manager, _client, _relay = account_env
    for credentials in ({"device_id": "d"}, {"settings_token": "refresh"}):
        acc = store.add_account("deepseek", "old-host-account", credentials)
        assert manager.cancel(acc["id"])["ok"]
        assert store.get_account(acc["id"]) is not None


def test_delete_and_cancel_require_confirmed_helper_exit(account_env, monkeypatch):
    _root, store, manager, _client, _relay = account_env
    acc = store.add_account("deepseek", "keep", {})
    monkeypatch.setattr(manager, "_stop_login", lambda *a, **k: False, raising=False)
    assert manager.delete_account(acc["id"])["ok"] is False
    assert manager.cancel(acc["id"])["ok"] is False
    assert store.get_account(acc["id"]) is not None


def test_delete_requires_confirmed_relay_exit(account_env):
    _root, store, manager, _client, relay = account_env
    acc = store.add_account("qwen", "keep", {"auth_token": "offline"})
    relay.stop_relay = lambda *a, **k: False
    assert manager.delete_account(acc["id"])["ok"] is False
    assert store.get_account(acc["id"]) is not None


def test_delete_cleans_exact_paths_and_preserves_key_scope(account_env):
    root, store, manager, _client, _relay = account_env
    acc = store.add_account("deepseek", "delete", {})
    aid = acc["id"]
    profiles = root / "browser_profiles"
    own = profiles / aid
    exact_session = profiles / "_session" / f"{aid}-012345abcdef"
    other = profiles / f"{aid}-other-account"
    old_host = profiles / "_session" / f"{aid}-legacy-host-profile"
    for path in (own, exact_session, other, old_host):
        path.mkdir(parents=True)
        (path / "sentinel").write_text("synthetic", encoding="utf-8")
    key = store.add_key("bound", accounts=[aid], models=["deepseek-chat"])
    result = manager.delete_account(aid)
    assert result["ok"] is True and result["deleted"] is True
    assert not own.exists() and not exact_session.exists()
    assert other.exists() and old_host.exists()
    saved = store.find_key_by_id(key["id"])
    assert saved["accounts"] == [aid]  # [] means unrestricted, never broaden on deletion.
    assert saved["models"] == ["deepseek-chat"]


def test_browser_cleanup_does_not_match_prefix_or_other_host(tmp_path, monkeypatch):
    storage = tmp_path / "host-a" / "browser_profiles" / "acc-1"
    calls = []
    records = [
        {"ProcessId": 101, "CommandLine": f'--user-data-dir="{storage}/EBWebView"'},
        {"ProcessId": 102, "CommandLine": f'--user-data-dir="{storage}-other/EBWebView"'},
        {"ProcessId": 103, "CommandLine": f'--other="{storage}" --user-data-dir="C:/other-host/browser_profiles/acc-1/EBWebView"'},
    ]

    def run(command, **kwargs):
        if command[0] == "powershell":
            return SimpleNamespace(stdout=json.dumps(records), returncode=0)
        calls.append(command)
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(lw.subprocess, "run", run)
    monkeypatch.setattr(lw.time, "sleep", lambda *_: None)
    lw._kill_webview_processes_for(storage)
    assert len(calls) == 1
    assert "101" in calls[0]
