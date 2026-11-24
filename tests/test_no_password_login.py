"""免密登录：开关闭环测试（覆盖默认关/开/免密成功/关闭恢复）。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store


@pytest.fixture()
def client(tmp_path):
    store = Store(tmp_path / "webai2api.db")
    import logging

    reg = ProviderRegistry(store, logging.getLogger("test.no_pw"))
    app = build_app(store, reg, logging.getLogger("test.no_pw"))
    return TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))


def test_login_mode_public(client):
    r = client.get("/admin/api/login/mode")
    assert r.status_code == 200
    assert r.json()["no_password"] is False  # 默认关


def test_password_required_by_default(client):
    r = client.post("/admin/api/login", json={"password": "wrong", "no_password": True})
    assert r.status_code == 200
    assert r.json()["ok"] is False, "开关关闭时即使声明 no_password 也要校验密码"


def test_enable_then_passwordless_login(client):
    tok = client.post("/admin/api/login", json={"password": "admin"}).json()["token"]
    h = {"X-Admin-Token": tok}
    r = client.post("/admin/api/settings", json={"no_password_login": "true"}, headers=h)
    assert r.json()["ok"] is True

    # 免密：空密码 + no_password=True
    r = client.post("/admin/api/login", json={"password": "", "no_password": True})
    assert r.json()["ok"] is True
    assert r.json()["no_password"] is True

    # 不带声明时仍要密码
    r2 = client.post("/admin/api/login", json={"password": ""})
    assert r2.json()["ok"] is False

    # 关闭后恢复校验
    tok2 = r.json()["token"]
    client.post("/admin/api/settings", json={"no_password_login": "false"},
                headers={"X-Admin-Token": tok2})
    assert client.get("/admin/api/login/mode").json()["no_password"] is False
    r3 = client.post("/admin/api/login", json={"password": "", "no_password": True})
    assert r3.json()["ok"] is False
