"""供应商平台级启停（2026-11-29）回归。

面板供应商卡片新增平台级启停开关：
- KV 设置 provider_disabled（JSON 数组）记录停用名单，改开关即时生效；
- 停用后网关拒绝该平台请求（友好 503，含平台显示名）、/v1/models 与
  /state.models 不再展示其模型、/state.providers 聚合下发 enabled 供面板渲染；
- x-account-id 显式点名（pick_by_id）不受停用限制（专家逃生门）。

覆盖：设置读写往返与容错、toggle 端点、/state 卡片形状（含自定义站点
base_url）、registry.pick/model_catalog 的停用行为、网关 503 端到端。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api.app import build_app
from webai2api.providers import (
    PROVIDER_DISABLED_KEY,
    PROVIDER_MODELS,
    ProviderRegistry,
    provider_disabled_set,
    set_provider_enabled,
)
from webai2api.store import Store

TOKEN_HDR = "X-Admin-Token"


@pytest.fixture(autouse=True)
def _isolated_models_config(monkeypatch, tmp_path):
    """models.json 指向测试私有路径：卡片模型数不受开发机 data/models.json 影响。"""
    from webai2api import models_config as mc

    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    yield


def _make(tmp_path: Path):
    """隔离 store + 真实 registry 的完整 app（/admin 需本机 Host）。"""
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.provtoggle")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger)
    client = TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )
    return store, registry, client


def _cards(client: TestClient) -> dict:
    """GET /state 的 providers 聚合转 {id: card}。"""
    state = client.get("/admin/api/state").json()
    return {c["id"]: c for c in state["providers"]}


# ── 1) 设置读写：往返 + 非法 JSON 容错 ──────────────────────

def test_disabled_set_roundtrip(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    assert provider_disabled_set(store) == set(), "默认无平台被停用"
    set_provider_enabled(store, "kimi", False)
    set_provider_enabled(store, "qwen", False)
    assert provider_disabled_set(store) == {"kimi", "qwen"}
    set_provider_enabled(store, "kimi", True)
    assert provider_disabled_set(store) == {"qwen"}
    # 写回的是排序后的 JSON 数组（排查/面板直读友好）
    assert json.loads(store.get_setting(PROVIDER_DISABLED_KEY)) == ["qwen"]


def test_disabled_set_tolerates_bad_json(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    for junk in ("{not json", "", "3", '"kimi"', '{"a": 1}', "null"):
        store.set_setting(PROVIDER_DISABLED_KEY, junk)
        assert provider_disabled_set(store) == set(), f"脏值 {junk!r} 应按空集处理"


# ── 2) toggle 端点：往返 / 未知平台 / state 联动 ────────────

def test_toggle_roundtrip_updates_state(tmp_path):
    store, registry, client = _make(tmp_path)
    store.add_account("kimi", "kimi号", {"auth_token": "t"})
    registry.refresh()
    try:
        r = client.post(
            "/admin/api/providers/toggle", json={"provider": "kimi", "enabled": False}
        )
        assert r.status_code == 200
        assert r.json() == {"ok": True, "provider": "kimi", "enabled": False}
        assert provider_disabled_set(store) == {"kimi"}
        cards = _cards(client)
        assert cards["kimi"]["enabled"] is False

        r = client.post(
            "/admin/api/providers/toggle", json={"provider": "kimi", "enabled": True}
        )
        assert r.json() == {"ok": True, "provider": "kimi", "enabled": True}
        assert provider_disabled_set(store) == set()
        assert _cards(client)["kimi"]["enabled"] is True
    finally:
        set_provider_enabled(store, "kimi", True)


def test_toggle_rejects_unknown_provider(tmp_path):
    _store, _registry, client = _make(tmp_path)
    r = client.post(
        "/admin/api/providers/toggle", json={"provider": "nope", "enabled": False}
    )
    assert r.json() == {"ok": False, "error": "未知平台"}
    # 内置平台名大小写/空白容忍
    r2 = client.post(
        "/admin/api/providers/toggle", json={"provider": " KIMI ", "enabled": False}
    )
    assert r2.json()["ok"] is True
    assert r2.json()["provider"] == "kimi"


def test_toggle_custom_site(tmp_path):
    store, registry, client = _make(tmp_path)
    store.add_account(
        "mysite", "自建站", {"auth_token": "k", "base_url": "https://api.example.com/v1"}
    )
    registry.refresh()
    try:
        r = client.post(
            "/admin/api/providers/toggle", json={"provider": "mysite", "enabled": False}
        )
        assert r.json()["ok"] is True, r.text
        assert _cards(client)["mysite"]["enabled"] is False
    finally:
        set_provider_enabled(store, "mysite", True)


# ── 3) /state.providers 卡片形状（含自定义站点 base_url）────

def test_state_provider_cards_shape(tmp_path):
    store, registry, client = _make(tmp_path)
    ds = store.add_account("deepseek", "ds好号", {"auth_token": "t1"})
    store.update_account(ds["id"], health="ok")
    store.add_account("deepseek", "ds坏号", {"auth_token": "t2"})  # health 空
    store.add_account("kimi", "kimi号", {"auth_token": "t3"})
    store.add_account(
        "mysite", "自建站", {"auth_token": "k", "base_url": "https://api.example.com/v1"}
    )
    registry.refresh()
    state = client.get("/admin/api/state").json()
    order = [c["id"] for c in state["providers"]]
    # 内置五家按 STATIC_PROVIDERS 顺序在前，自定义站点 sorted 在后
    assert order[:5] == ["deepseek", "chatglm", "kimi", "qwen", "cantrust"]
    assert order[5:] == ["mysite"]
    cards = {c["id"]: c for c in state["providers"]}
    assert cards["deepseek"] == {
        "id": "deepseek",
        "name": "DeepSeek",
        "url": "https://chat.deepseek.com",
        "custom": False,
        "enabled": True,
        "accounts_total": 2,
        "accounts_ok": 1,  # 只有 health=ok 且 enabled 的算好号
        "models": len(PROVIDER_MODELS["deepseek"]),
    }
    my = cards["mysite"]
    assert my["custom"] is True
    assert my["url"] == "https://api.example.com/v1", "自定义站点取账号行 base_url"
    assert my["accounts_total"] == 1
    assert isinstance(my["name"], str) and my["name"], "无元数据回退 provider 名"
    assert cards["chatglm"]["name"] == "智谱清言"
    assert cards["chatglm"]["accounts_total"] == 0, "没账号的内置平台也出卡片"


# ── 4) registry.pick / model_catalog 的停用行为 ─────────────

def test_registry_pick_and_catalog_respect_disable(tmp_path):
    store, registry, _client = _make(tmp_path)
    ds = store.add_account("deepseek", "ds", {"auth_token": "t"})
    store.add_account("chatglm", "glm", {"auth_token": "t"})
    registry.refresh()
    assert registry.pick("deepseek-chat") is not None
    assert registry.pick("a" * 24) is not None, "智谱智能体 ID 分支正常可选"

    set_provider_enabled(store, "deepseek", False)
    set_provider_enabled(store, "chatglm", False)
    try:
        assert registry.is_disabled("deepseek")
        assert registry.disabled_providers() == ["chatglm", "deepseek"]
        assert registry.pick("deepseek-chat") is None, "停用平台 pick 返 None"
        assert registry.pick("a" * 24) is None, "智能体分支同样被停用拦住"
        # 显式点名账号不受停用限制（x-account-id 逃生门）
        assert registry.pick_by_id(ds["id"]) is not None
        ids = [m["id"] for m in registry.model_catalog()]
        assert "deepseek-chat" not in ids and "deepseek-reasoner" not in ids
        assert not any(i.lower().startswith("glm") for i in ids), "GLM 模型不再展示"
        assert "kimi-k3" in ids, "未停用平台照常展示"
    finally:
        set_provider_enabled(store, "deepseek", True)
        set_provider_enabled(store, "chatglm", True)
    assert registry.pick("deepseek-chat") is not None, "重新启用后恢复可选"


# ── 5) 网关层：停用平台请求 → 友好 503 ──────────────────────

def test_gateway_disabled_platform_returns_503(tmp_path):
    store, registry, client = _make(tmp_path)
    store.add_account("deepseek", "号", {"auth_token": "tok"})
    registry.refresh()
    r = client.post("/admin/api/login", json={"password": "admin"})
    tok = r.json()["token"]
    r = client.post("/admin/api/keys", json={"name": "K"}, headers={TOKEN_HDR: tok})
    assert r.json().get("ok") is True, r.text
    key = r.json()["key"]["key"]

    r = client.post(
        "/admin/api/providers/toggle", json={"provider": "deepseek", "enabled": False}
    )
    assert r.json()["ok"] is True
    try:
        r = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert r.status_code == 503, r.text
        body = r.json()["error"]
        assert body["type"] == "unavailable"
        assert "停用" in body["message"], "提示要可行动（说明去面板开启）"
        assert "DeepSeek" in body["message"], "带平台显示名"
        # /v1/models 也不再展示该平台模型
        ids = [
            m["id"] for m in client.get(
                "/v1/models", headers={"Authorization": f"Bearer {key}"}
            ).json()["data"]
        ]
        assert "deepseek-chat" not in ids
        assert "deepseek-reasoner" not in ids
    finally:
        set_provider_enabled(store, "deepseek", True)
