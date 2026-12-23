from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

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
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *args: None)
    monkeypatch.setattr(ProviderRegistry, "refresh", lambda *args: None)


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
        lambda self, acc_id: (called.setdefault("id", acc_id), {"ok": True})[1],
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


def test_login_status_carries_started_at(tmp_path, monkeypatch):
    """插件靠 started_at 识别 sidecar 重启（登录会话已随进程丢失）。"""
    monkeypatch.setattr(LoginManager, "start", lambda self, acc_id: {"ok": True})
    store, client = _client(tmp_path)
    sv = client.post(
        "/internal/login/start", json={"platform": "deepseek"}, headers=_auth()
    ).json()["session"]
    r = client.get(f"/internal/login/status/{sv}", headers=_auth())
    assert r.status_code == 200
    assert isinstance(r.json().get("started_at"), (int, float))


def test_login_pending_claims_completed_login(tmp_path, monkeypatch):
    """重启后插件改调 pending 认领：有已完成未认领的账号就返回它。"""
    monkeypatch.setattr(LoginManager, "start", lambda self, acc_id: {"ok": True})
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "ds", {"auth_token": "t"})
    login_mod.write_state(acc["id"], "success", "登录成功")
    r = client.get("/internal/login/pending/deepseek", headers=_auth())
    assert r.status_code == 200
    assert r.json() == {"ok": True, "account_id": acc["id"]}
    # 已认领过（marker 存在）就不能重复交回去
    r2 = client.get("/internal/login/pending/deepseek", headers=_auth())
    assert r2.json()["account_id"] == ""


def test_login_pending_rejects_unknown_platform(tmp_path):
    _store, client = _client(tmp_path)
    r = client.get("/internal/login/pending/notaplatform", headers=_auth())
    assert r.status_code == 400


def test_login_status_success_then_claim_allows_new_session(tmp_path, monkeypatch):
    started = []

    def start(self, acc_id):
        started.append(acc_id)
        login_mod.write_state(acc_id, "opening")
        return {"ok": True}

    monkeypatch.setattr(LoginManager, "start", start)
    store, client = _client(tmp_path)
    first = client.post(
        "/internal/login/start", json={"platform": "deepseek"}, headers=_auth()
    ).json()["session"]
    store.update_account(first, auth_token="test-login-token")
    login_mod.write_state(first, "success", "登录成功")
    marker = login_mod.state_path(first).with_suffix(".claimed")

    for _ in range(2):
        r = client.get(f"/internal/login/status/{first}", headers=_auth())
        assert r.status_code == 200
        assert r.json()["state"]["status"] == "success"
        assert not marker.exists(), "读取状态不能认领登录结果"

    r = client.post(f"/internal/login/claim/{first}", headers=_auth())
    assert r.status_code == 200
    assert r.json() == {"ok": True, "account_id": first}
    assert marker.exists()

    r = client.post(
        "/internal/login/start", json={"platform": "deepseek"}, headers=_auth()
    )
    assert r.status_code == 200
    second = r.json()["session"]
    assert second != first
    assert not r.json().get("reused")
    assert started == [first, second]
    assert len(store.list_accounts("deepseek")) == 2


@pytest.mark.parametrize("credential", ["auth_token", "cookie"])
def test_login_claim_targets_exact_session_and_is_idempotent(tmp_path, credential):
    store, client = _client(tmp_path)
    other = store.add_account("deepseek", "other", {"auth_token": "other-token"})
    target = store.add_account("deepseek", "target", {credential: "target-value"})
    for acc in (other, target):
        login_mod.write_state(acc["id"], "success")

    for _ in range(2):
        r = client.post(f"/internal/login/claim/{target['id']}", headers=_auth())
        assert r.status_code == 200
        assert r.json() == {"ok": True, "account_id": target["id"]}
        assert "target-value" not in r.text
        assert login_mod.state_path(target["id"]).with_suffix(".claimed").exists()
        assert not login_mod.state_path(other["id"]).with_suffix(".claimed").exists()

    # 按平台兜底认领仍能取到另一个账号，但不能重领指定的 target。
    r = client.get("/internal/login/pending/deepseek", headers=_auth())
    assert r.json() == {"ok": True, "account_id": other["id"]}
    assert client.get(
        "/internal/login/pending/deepseek", headers=_auth()
    ).json()["account_id"] == ""


@pytest.mark.parametrize("status", ["idle", "opening", "waiting", "error", "success"])
def test_login_claim_rejects_incomplete_login(tmp_path, status):
    store, client = _client(tmp_path)
    credentials = {} if status == "success" else {"auth_token": "old-token"}
    acc = store.add_account("deepseek", "not-ready", credentials)
    login_mod.write_state(acc["id"], status)

    r = client.post(f"/internal/login/claim/{acc['id']}", headers=_auth())
    assert r.status_code == 409
    assert r.json()["ok"] is False
    assert not login_mod.state_path(acc["id"]).with_suffix(".claimed").exists()


def test_login_claim_missing_session(tmp_path):
    _, client = _client(tmp_path)
    r = client.post("/internal/login/claim/acc-missing", headers=_auth())
    assert r.status_code == 404
    assert r.json()["ok"] is False
    assert not login_mod.state_path("acc-missing").with_suffix(".claimed").exists()


def test_login_claim_rejects_path_traversal(tmp_path):
    _, client = _client(tmp_path)
    r = client.post("/internal/login/claim/..%5C..%5Csecret", headers=_auth())
    assert r.status_code == 400


def test_login_manager_new_round_clears_claim(tmp_path, monkeypatch):
    store = Store(tmp_path / "data" / "webai2api.db")
    mgr = LoginManager(store, None, logging.getLogger("webai2api.test.login"))
    acc = store.add_account("deepseek", "DS", {"auth_token": "test-token"})
    login_mod.write_state(acc["id"], "success")
    marker = login_mod.state_path(acc["id"]).with_suffix(".claimed")
    marker.write_text("1", encoding="utf-8")
    monkeypatch.setattr(mgr, "_kill_leftover_browsers", lambda acc_id: None)
    monkeypatch.setattr(
        login_mod.subprocess, "Popen", lambda *args, **kwargs: SimpleNamespace(
            pid=123, poll=lambda: None
        )
    )

    assert mgr.start(acc["id"]) == {"ok": True}
    assert not marker.exists(), "旧登录的认领不能影响同账号的新一轮登录"
    assert mgr.is_pending(acc["id"]) is True
    login_mod.write_state(acc["id"], "success")
    assert mgr.pending("deepseek") == acc["id"]
