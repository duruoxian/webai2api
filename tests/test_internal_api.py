from __future__ import annotations

import logging
import os
import time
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
    logger = logging.getLogger("webai2api.test.internal")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger, headless=True, internal_token=TOKEN)
    return store, TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_all_internal_endpoints_require_token(tmp_path):
    """防止新增 /internal 端点漏写鉴权（登录提示页是唯一公开例外）。"""
    store, client = _client(tmp_path)
    # 用 openapi 枚举全部内部端点；登录提示页是唯一公开例外。
    spec = client.get("/openapi.json").json()
    paths = [p for p in spec.get("paths", {}) if p.startswith("/internal")]
    assert len(paths) >= 7
    for path in paths:
        if path == "/internal/login/{session}" and "get" in spec["paths"][path]:
            methods = [m for m in spec["paths"][path] if m != "get"]
        else:
            methods = list(spec["paths"][path])
        for method in methods:
            resp = client.request(method.upper(), path.replace("{session}", "acc-1"))
            assert resp.status_code == 401, f"{method} {path} 未鉴权"


def test_meta_declares_request_only_legacy_deepseek_compatibility(tmp_path):
    _, client = _client(tmp_path)
    response = client.get("/internal/meta", headers=_auth())
    assert response.status_code == 200
    capability = response.json()["capabilities"]["legacyDeepSeek"]
    assert capability == {
        "supported": True,
        "request_only": True,
        "models": ["deepseek-chat", "deepseek-r1", "deepseek-reasoner"],
    }


def test_internal_requires_token(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/internal/accounts").status_code == 401
    assert client.post("/internal/login/start", json={"platform": "deepseek"}).status_code == 401


def test_accounts_list_has_no_secrets(tmp_path):
    store, client = _client(tmp_path)
    store.add_account("deepseek", "测试号", {"auth_token": "secret", "cookie": "c=1"}, "")
    data = client.get("/internal/accounts", headers=_auth()).json()
    acc = data["accounts"][0]
    assert acc["provider"] == "deepseek"
    assert acc["name"] == "测试号"
    assert "auth_token" not in acc
    assert "cookie" not in acc
    assert acc["login_pending"] is False


def test_accounts_filter_by_platform(tmp_path):
    store, client = _client(tmp_path)
    store.add_account("deepseek", "DS", {}, "")
    store.add_account("kimi", "KM", {}, "")
    data = client.get("/internal/accounts", params={"platform": "kimi"}, headers=_auth()).json()
    assert [a["provider"] for a in data["accounts"]] == ["kimi"]


def test_usage_has_display_window_and_no_fake_used(tmp_path):
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "测试号", {}, "")
    store.bump_stat(acc["id"], time.strftime("%Y-%m-%d"), "requests", 3)
    data = client.get(
        "/internal/usage", params={"account": acc["id"]}, headers=_auth()
    ).json()
    w = data["usage"]["windows"][0]
    assert "used" not in w, "没有真实额度时不得伪造 used"
    assert "3" in w["display"]
    assert w["aside"] is True


def test_usage_unknown_account_404(tmp_path):
    _, client = _client(tmp_path)
    r = client.get("/internal/usage", params={"account": "nope"}, headers=_auth())
    assert r.status_code == 404


def test_create_account_with_api_key_idempotent(tmp_path):
    store, client = _client(tmp_path)
    body = {"platform": "deepseek", "name": "DS", "key": "sk-test"}
    r1 = client.post("/internal/accounts", json=body, headers=_auth())
    assert r1.status_code == 200
    assert "sk-test" not in r1.text
    r2 = client.post("/internal/accounts", json=body, headers=_auth())
    assert r2.json()["existing"] is True
    assert r1.json()["account"]["id"] == r2.json()["account"]["id"]
    acc = store.get_account(r1.json()["account"]["id"])
    assert acc["auth_token"] == "sk-test"


def test_login_page_is_public_html(tmp_path):
    _, client = _client(tmp_path)
    r = client.get("/internal/login/acc-1")
    assert r.status_code == 200
    assert "登录窗口已打开" in r.text


def test_active_login_reuses_one_window_per_platform(tmp_path, monkeypatch):
    """重复点击登录时复用同平台已在进行的窗口，不再堆窗口。"""
    from webai2api import login as login_mod

    store = Store(tmp_path / "db.sqlite")
    acc = store.add_account("deepseek", "x", {}, "")
    mgr = login_mod.LoginManager(store, None, logging.getLogger("webai2api.test.login"))

    class Alive:
        def poll(self):
            return None

    mgr._procs[acc["id"]] = Alive()
    monkeypatch.setattr(login_mod, "read_state", lambda _id: {"status": "waiting"})
    assert mgr.active("deepseek") == acc["id"]
    assert mgr.active("kimi") == ""


def test_pending_login_is_claimed_once(tmp_path, monkeypatch):
    """登录已成功但 Magpie 没等到结果时，再次点登录直接认领，不重开窗口。"""
    from webai2api import login as login_mod

    store = Store(tmp_path / "db2.sqlite")
    acc = store.add_account("kimi", "k", {"auth_token": "tok"}, "")
    mgr = login_mod.LoginManager(store, None, logging.getLogger("webai2api.test.login"))
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    login_mod.write_state(acc["id"], "success")

    assert mgr.pending("kimi") == acc["id"]
    assert mgr.pending("kimi") == ""  # 已认领，不再重复返回
    assert mgr.pending("qwen") == ""


def test_login_helper_imports_sys_for_excepthook():
    """回归：helper 用 sys.excepthook 记崩溃日志，漏 import sys 会一启动就崩。"""
    from webai2api import login_webview

    assert hasattr(login_webview, "sys")
    assert callable(login_webview.sys.excepthook)


def test_deepseek_40003_counts_as_auth_failure():
    """PoW challenge 的 40003/Authorization Failed 必须按鉴权失败处理，
    否则会被当成临时故障重试五次。"""
    from webai2api.gateway import _classify_error
    from webai2api.adapters.deepseek.services.deepseek_client import UpstreamAPIError

    assert _classify_error(UpstreamAPIError(
        status_code=403,
        message="获取 PoW challenge 失败: 上游返回 data 为空（code=40003, msg=Authorization Failed）",
    )) == "auth"
    assert _classify_error(UpstreamAPIError(
        status_code=403,
        message="DeepSeek 登录已失效（40003），请在 Magpie 里重新登录该账号",
    )) == "auth"


def test_accounts_list_carries_note_and_hint_for_reconcile(tmp_path):
    """对账要用的两个字段：note（Magpie auth key）与 hint（恒空，形状不变）。"""
    store, client = _client(tmp_path)
    store.add_account("deepseek", "DS", {"auth_token": "sk-abcd1234"}, "webai2api#k1")
    store.add_account("kimi", "KM", {"auth_token": "secret"}, "")
    rows = client.get("/internal/accounts", headers=_auth()).json()["accounts"]
    ds = next(a for a in rows if a["provider"] == "deepseek")
    km = next(a for a in rows if a["provider"] == "kimi")
    assert ds["note"] == "webai2api#k1"
    assert ds["hint"] == "", "hint 键保留但恒为空串（不再暴露任何 token 片段）"
    assert ds["created_at"] > 0
    assert km["hint"] == ""


def test_create_account_records_magpie_note(tmp_path):
    store, client = _client(tmp_path)
    body = {"platform": "deepseek", "name": "DS", "key": "sk-test", "note": "webai2api#abc"}
    r = client.post("/internal/accounts", json=body, headers=_auth())
    assert r.status_code == 200
    acc = store.get_account(r.json()["account"]["id"])
    assert acc["note"] == "webai2api#abc"
    # 同 key 再来一次会补记旧的空 note（历史账号也能被对账认出来）
    body2 = dict(body, note="webai2api#def")
    r2 = client.post("/internal/accounts", json=body2, headers=_auth())
    assert r2.json()["existing"] is True
    assert store.get_account(acc["id"])["note"] == "webai2api#abc", "已有 note 不被覆盖"


def test_delete_account_removes_it_and_is_idempotent(tmp_path):
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "DS", {"auth_token": "x"}, "")
    r = client.delete(f"/internal/accounts/{acc['id']}", headers=_auth())
    assert r.status_code == 200 and r.json()["deleted"] is True
    assert store.get_account(acc["id"]) is None
    r2 = client.delete(f"/internal/accounts/{acc['id']}", headers=_auth())
    assert r2.status_code == 200 and r2.json()["deleted"] is False


@pytest.mark.parametrize("status", ["opening", "waiting"])
@pytest.mark.parametrize("tracked", [False, True])
def test_accounts_protect_eleven_minute_login(tmp_path, monkeypatch, status, tracked):
    def start(self, acc_id):
        if tracked:
            self._procs[acc_id] = SimpleNamespace(poll=lambda: None)
        login_mod.write_state(acc_id, status)
        return {"ok": True}

    monkeypatch.setattr(LoginManager, "start", start)
    store, client = _client(tmp_path)
    old = time.time() - 11 * 60
    monkeypatch.setattr("webai2api.store._now", lambda: old)
    r = client.post(
        "/internal/login/start", json={"platform": "deepseek"}, headers=_auth()
    )
    assert r.status_code == 200
    sid = r.json()["session"]
    os.utime(login_mod.state_path(sid), (old, old))

    for _ in range(2):
        r = client.get("/internal/accounts", headers=_auth())
        assert r.status_code == 200
        row = next(a for a in r.json()["accounts"] if a["id"] == sid)
        assert row["created_at"] == old
        assert row["login_pending"] is True
        assert not login_mod.state_path(sid).with_suffix(".claimed").exists()
    assert store.get_account(sid) is not None


@pytest.mark.parametrize("status", ["opening", "waiting"])
def test_accounts_expire_abandoned_login(tmp_path, status):
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "abandoned", {})
    login_mod.write_state(acc["id"], status)
    old = time.time() - 30 * 60 - 1
    os.utime(login_mod.state_path(acc["id"]), (old, old))

    r = client.get("/internal/accounts", headers=_auth())
    assert r.status_code == 200
    assert r.json()["accounts"][0]["login_pending"] is False


def test_accounts_pending_lifetime_uses_login_state_timestamp(tmp_path, monkeypatch):
    store, client = _client(tmp_path)
    old = time.time() - 2 * 24 * 60 * 60
    monkeypatch.setattr("webai2api.store._now", lambda: old)
    acc = store.add_account("deepseek", "old-account-new-login", {})
    login_mod.write_state(acc["id"], "waiting")

    row = client.get("/internal/accounts", headers=_auth()).json()["accounts"][0]
    assert row["created_at"] == old
    assert row["login_pending"] is True


def test_accounts_do_not_protect_exited_login_helper(tmp_path, monkeypatch):
    def start(self, acc_id):
        self._procs[acc_id] = SimpleNamespace(poll=lambda: 0)
        login_mod.write_state(acc_id, "waiting")
        return {"ok": True}

    monkeypatch.setattr(LoginManager, "start", start)
    _, client = _client(tmp_path)
    client.post(
        "/internal/login/start", json={"platform": "deepseek"}, headers=_auth()
    )
    row = client.get("/internal/accounts", headers=_auth()).json()["accounts"][0]
    assert row["login_pending"] is False


def test_accounts_completed_login_pending_until_claim(tmp_path):
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "completed", {"auth_token": "test-login-secret"})
    login_mod.write_state(acc["id"], "success")
    old = time.time() - 24 * 60 * 60
    os.utime(login_mod.state_path(acc["id"]), (old, old))
    marker = login_mod.state_path(acc["id"]).with_suffix(".claimed")

    for _ in range(2):
        r = client.get("/internal/accounts", headers=_auth())
        assert r.status_code == 200
        assert r.json()["accounts"][0]["login_pending"] is True
        assert "test-login-secret" not in r.text
        assert "auth_token" not in r.json()["accounts"][0]
        assert not marker.exists(), "账号发现不能消费未认领的登录结果"

    r = client.post(f"/internal/login/claim/{acc['id']}", headers=_auth())
    assert r.status_code == 200
    row = client.get("/internal/accounts", headers=_auth()).json()["accounts"][0]
    assert row["login_pending"] is False


@pytest.mark.parametrize("status", ["idle", "error", "success"])
def test_accounts_without_active_or_completed_credentials_not_pending(tmp_path, status):
    store, client = _client(tmp_path)
    acc = store.add_account("deepseek", "placeholder", {})
    login_mod.write_state(acc["id"], status)
    row = client.get("/internal/accounts", headers=_auth()).json()["accounts"][0]
    assert row["login_pending"] is False


def test_usage_surfaces_expired_and_disabled_account_status(tmp_path):
    store, client = _client(tmp_path)
    expired = store.add_account("kimi", "过期号", {"auth_token": "tok"}, "")
    store.update_account(expired["id"], enabled=0, health="expired")
    keys_lost = store.add_account("deepseek", "密钥失效号", {}, "")
    store.update_account(keys_lost["id"], enabled=1, health="keys_lost")
    disabled = store.add_account("chatglm", "停用号", {"auth_token": "tok"}, "")
    store.update_account(disabled["id"], enabled=0, health="")

    r_exp = client.get("/internal/usage", params={"account": expired["id"]}, headers=_auth())
    assert r_exp.status_code == 200 and r_exp.json()["ok"] is True
    u_exp = r_exp.json()["usage"]
    assert "已过期" in u_exp["error"]
    assert u_exp["windows"][0]["name"] == "状态"
    assert u_exp["windows"][0]["display"] == "已过期"
    assert u_exp["windows"][1]["name"] == "今日请求"
    assert all("used" not in w for w in u_exp["windows"])

    r_kl = client.get("/internal/usage", params={"account": keys_lost["id"]}, headers=_auth())
    assert r_kl.status_code == 200 and r_kl.json()["ok"] is True
    u_kl = r_kl.json()["usage"]
    assert "密钥失效" in u_kl["error"]
    assert u_kl["windows"][0]["display"] == "密钥失效"
    assert u_kl["windows"][1]["name"] == "今日请求"
    assert all("used" not in w for w in u_kl["windows"])

    r_dis = client.get("/internal/usage", params={"account": disabled["id"]}, headers=_auth())
    assert r_dis.status_code == 200 and r_dis.json()["ok"] is True
    u_dis = r_dis.json()["usage"]
    assert "已停用" in u_dis["error"]
    assert u_dis["windows"][0]["display"] == "已停用"
    assert u_dis["windows"][1]["name"] == "今日请求"
    assert all("used" not in w for w in u_dis["windows"])

    # Pool query when only expired accounts exist also surfaces error.
    r_pool = client.get("/internal/usage", params={"platform": "kimi"}, headers=_auth())
    assert r_pool.status_code == 200 and r_pool.json()["ok"] is True
    u_pool = r_pool.json()["usage"]
    assert "已过期" in u_pool["error"]
    assert u_pool["windows"][0]["display"] == "已过期"
    assert all("used" not in w for w in u_pool["windows"])
