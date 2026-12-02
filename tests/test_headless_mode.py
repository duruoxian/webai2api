from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

TOKEN = "test-internal-token"


def _client(tmp_path: Path, headless: bool = True) -> tuple[Store, TestClient]:
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.headless")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger, headless=headless, internal_token=TOKEN)
    return store, TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_headless_hides_admin_panel(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/admin").status_code == 404
    assert client.get("/admin/static/index.html").status_code == 404


def test_headless_hides_system_api(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/system").status_code == 404


def test_headless_keeps_gateway_and_health(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/health").status_code == 200
    r = client.get("/v1/models", headers=_auth())
    assert r.status_code == 200


def test_internal_key_rejects_wrong_token(tmp_path):
    _, client = _client(tmp_path)
    r = client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_headless_requires_internal_token(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.headless")
    registry = ProviderRegistry(store, logger)
    with pytest.raises(ValueError, match="internal_token"):
        build_app(store, registry, logger, headless=True, internal_token="")


def test_ensure_internal_key_is_idempotent(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    a = store.ensure_internal_key(TOKEN)
    b = store.ensure_internal_key(TOKEN)
    assert a["id"] == b["id"]
    assert store.find_key(TOKEN)["name"] == "magpie-plugin"
