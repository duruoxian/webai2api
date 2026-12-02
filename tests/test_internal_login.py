from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api import login as login_mod
from webai2api.app import build_app
from webai2api.login import LoginManager
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

TOKEN = "test-internal-token"


@pytest.fixture(autouse=True)
def _login_state_in_tmp(tmp_path, monkeypatch):
    d = tmp_path / "login_state"
    d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(login_mod, "_state_dir", lambda: d)


def _client(tmp_path: Path) -> tuple[Store, TestClient]:
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.login")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger, headless=True, internal_token=TOKEN)
    return store, TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_login_start_creates_placeholder_account(tmp_path, monkeypatch):
    monkeypatch.setattr(LoginManager, "start", lambda self, acc_id: {"ok": True})
    store, client = _client(tmp_path)
    r = client.post(
        "/internal/login/start", json={"platform": "deepseek"}, headers=_auth()
    )
    assert r.status_code == 200
    sid = r.json()["session"]
    acc = store.get_account(sid)
    assert acc["provider"] == "deepseek"
    assert acc["name"] == "登录中"


def test_login_start_rejects_unknown_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(LoginManager, "start", lambda self, acc_id: {"ok": True})
    _, client = _client(tmp_path)
    r = client.post(
        "/internal/login/start", json={"platform": "unknown"}, headers=_auth()
    )
    assert r.status_code == 400


def test_login_status_reports_state(tmp_path, monkeypatch):
    monkeypatch.setattr(LoginManager, "start", lambda self, acc_id: {"ok": True})
    monkeypatch.setattr(
        LoginManager,
        "state",
        lambda self, acc_id: {"status": "waiting", "message": "扫码中"},
    )
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "我的号", {}, "")
    data = client.get(f"/internal/login/status/{acc['id']}", headers=_auth()).json()
    assert data["state"]["status"] == "waiting"
    assert data["account"]["name"] == "我的号"


def test_login_cancel_calls_manager(tmp_path, monkeypatch):
    called = {}
    monkeypatch.setattr(
        LoginManager,
        "cancel",
        lambda self, acc_id: called.setdefault("id", acc_id) or {"ok": True},
    )
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "登录中", {}, "")
    r = client.post(f"/internal/login/cancel/{acc['id']}", headers=_auth())
    assert r.status_code == 200
    assert called["id"] == acc["id"]


def test_login_manager_cancel_removes_empty_placeholder(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    lm = LoginManager(store, None, logging.getLogger("webai2api.test.login.cancel"))
    acc = store.add_account("deepseek", "登录中", {}, "")
    r = lm.cancel(acc["id"])
    assert r["ok"] is True
    assert r.get("removed") is True
    assert store.get_account(acc["id"]) is None


def test_login_status_rejects_path_traversal(tmp_path, monkeypatch):
    _, client = _client(tmp_path)
    r = client.get(
        "/internal/login/status/..%5C..%5Csecret", headers=_auth()
    )
    assert r.status_code == 400


def test_checkin_inactive(tmp_path):
    _, client = _client(tmp_path)
    r = client.post("/internal/checkin", json={"account": "x"}, headers=_auth())
    assert r.status_code == 200
    assert r.json()["outcome"] == "inactive"


def test_refresh_reports_login_state(tmp_path, monkeypatch):
    monkeypatch.setattr(
        LoginManager,
        "state",
        lambda self, acc_id: {"status": "idle", "message": ""},
    )
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "我的号", {}, "")
    r = client.post(
        "/internal/refresh", json={"account": acc["id"]}, headers=_auth()
    )
    assert r.status_code == 200
    assert r.json()["state"]["status"] == "idle"
