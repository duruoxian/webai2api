"""模型目录只展示「真能服务」的平台（2026-12-03）。

之前 /v1/models 只要账号有 token 就算可用：DeepSeek 账号 health=expired 后
模型仍然亮着，客户端选它只会拿到 401。现在与选号同口径——enabled=0 或
health=expired 的账号不算可用，对应平台的模型从目录里消失。
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from webai2api import models_config as mc
from webai2api.providers import ProviderRegistry
from webai2api.store import Store


@pytest.fixture(autouse=True)
def _isolated_models_config(monkeypatch, tmp_path):
    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    yield


def _registry(tmp_path: Path) -> tuple[Store, ProviderRegistry]:
    store = Store(tmp_path / "data" / "webai2api.db")
    return store, ProviderRegistry(store, logging.getLogger("webai2api.test.catalog"))


def _ids(registry: ProviderRegistry) -> set[str]:
    return {m["id"] for m in registry.model_catalog()}


def test_expired_account_hides_platform_models(tmp_path):
    store, registry = _registry(tmp_path)
    store.add_account("deepseek", "ds", {"auth_token": "t"})
    glm = store.add_account("chatglm", "glm", {"auth_token": "t"})
    registry.refresh()
    assert "deepseek-v4.1-flash" in _ids(registry)

    # 凭证过期：DeepSeek 模型不再对外展示，智谱不受影响
    store.set_account_health(store.list_accounts("deepseek")[0]["id"], "expired")
    registry.refresh()
    ids = _ids(registry)
    assert "deepseek-v4.1-flash" not in ids
    assert "GLM-5.3" in ids
    assert glm["id"], "账号仍在库里，只是不参与展示/选号"


def test_disabled_account_hides_platform_models(tmp_path):
    store, registry = _registry(tmp_path)
    store.add_account("deepseek", "ds", {"auth_token": "t"})
    store.add_account("chatglm", "glm", {"auth_token": "t"})
    registry.refresh()
    store.update_account(store.list_accounts("deepseek")[0]["id"], enabled=0)
    registry.refresh()
    ids = _ids(registry)
    assert "deepseek-v4.1-flash" not in ids
    assert "GLM-5.3" in ids


def test_recovered_account_returns_to_catalog(tmp_path):
    """健康检查把 health 置回 ok 后，模型重新出现（可恢复）。"""
    store, registry = _registry(tmp_path)
    acc = store.add_account("deepseek", "ds", {"auth_token": "t"})
    store.add_account("chatglm", "glm", {"auth_token": "t"})  # 有可用平台，避免全量兜底
    store.set_account_health(acc["id"], "expired")
    registry.refresh()
    assert "deepseek-v4.1-flash" not in _ids(registry)
    store.set_account_health(acc["id"], "ok")
    registry.refresh()
    assert "deepseek-v4.1-flash" in _ids(registry)
