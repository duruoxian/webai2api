"""MAIN application boundary regressions with synthetic ASGI traffic only."""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from webai2api import app as app_mod
from test_service_lifecycle import app_dependencies, Store


@pytest.fixture
def service(app_dependencies, monkeypatch):
    router = APIRouter()

    @router.post("/admin/api/offline-write")
    async def write():
        return {"ok": True}

    @router.get("/offline-error")
    async def error():
        raise RuntimeError("offline-private-credential-do-not-return")

    @router.post("/v1/offline-body")
    async def body(request: Request):
        # A legacy handler may catch receive exceptions; the outer boundary
        # still must not downgrade an overflow into a successful response.
        try:
            raw = await request.body()
            return {"length": len(raw)}
        except Exception:
            return {"legacy_caught_error": True}

    monkeypatch.setattr(app_mod, "create_gateway_router", lambda *a: router)
    app = app_mod.build_app(Store(), app_dependencies, logging.getLogger("test.app.safety"))
    return app


@pytest.mark.parametrize("headers", [
    {"Origin": "http://127.0.0.1:8801"},
    {"Origin": "null"},
    {"Origin": "http://user@127.0.0.1:8800"},
    {"Referer": "https://external.invalid/path"},
    {"Sec-Fetch-Site": "same-origin"},
    {"Origin": "http://127.0.0.1:8800", "Sec-Fetch-Site": "same-site"},
])
def test_browser_management_write_requires_verified_same_origin(service, headers):
    with TestClient(service, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 1234)) as client:
        assert client.post("/admin/api/offline-write", headers=headers).status_code == 403


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://127.0.0.1:8800", "Sec-Fetch-Site": "same-origin"}])
def test_same_origin_and_local_script_writes_remain_compatible(service, headers):
    with TestClient(service, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 1234)) as client:
        assert client.post("/admin/api/offline-write", headers=headers).status_code == 200


def test_unhandled_error_is_redacted_and_correlated(service):
    with TestClient(service, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 1234),
                    raise_server_exceptions=False) as client:
        response = client.get("/offline-error", headers={"X-Request-Id": "offline-error-1"})
    assert response.status_code == 500
    assert "offline-private-credential" not in response.text
    assert response.headers["x-request-id"] == "offline-error-1"
    assert response.json()["error"]["request_id"] == "offline-error-1"
    assert "offline-private-credential" not in json.dumps(service.state.recent_errors)


@pytest.mark.parametrize("declared", [None, "1"])
def test_actual_streaming_body_limit_rejects_overflow_and_stops_reading(service, monkeypatch, declared):
    # Keep the test small; production remains at the existing 32 MiB limit.
    monkeypatch.setattr(app_mod, "MAX_BODY_BYTES", 8)
    router = APIRouter()

    @router.post("/v1/offline-body")
    async def read_body(request: Request):
        try:
            return {"size": len(await request.body())}
        except Exception:
            return {"wrong_success": True}

    monkeypatch.setattr(app_mod, "create_gateway_router", lambda *a: router)
    registry = SimpleNamespace(available=lambda: [])
    app = app_mod.build_app(Store(), registry, logging.getLogger("test.body.limit"))
    events = [
        {"type": "http.request", "body": b"12345", "more_body": True},
        {"type": "http.request", "body": b"67890", "more_body": True},
        {"type": "http.request", "body": b"must-not-read", "more_body": False},
    ]
    sent = []
    reads = []
    headers = [(b"host", b"127.0.0.1:8800")]
    if declared is not None:
        headers.append((b"content-length", declared.encode()))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/v1/offline-body",
             "raw_path": b"/v1/offline-body", "query_string": b"", "headers": headers,
             "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8800)}

    async def receive():
        reads.append(True)
        if events:
            return events.pop(0)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    assert next(m["status"] for m in sent if m["type"] == "http.response.start") == 413
    assert len(reads) == 2
    assert events[0]["body"] == b"must-not-read"
