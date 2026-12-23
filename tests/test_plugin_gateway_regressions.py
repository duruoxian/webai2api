"""Plugin-facing gateway regressions; fake stores/accounts, no upstream traffic."""
from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from webai2api import gateway as gw, models_config as mc
from webai2api.anthropic_adapter import AnthropicStreamTranslator
from webai2api.adapters.deepseek.services.translator import _resolve_model_and_type


ENDPOINTS = ("/v1/chat/completions", "/v1/messages")


def _chunk(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _frames(objects):
    for obj in objects:
        yield "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
    yield "data: [DONE]\n\n"


def _parse_sse(text):
    return [json.loads(line[6:]) for line in text.splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"]


def _assert_tool_blocks(events, expected):
    blocks = {}
    open_index = None
    for event in events:
        kind = event["type"]
        if kind == "content_block_start":
            assert open_index is None, "Anthropic blocks must remain serial"
            open_index = event["index"]
            block = event["content_block"]
            blocks[open_index] = {**block, "arguments": ""}
        elif kind == "content_block_delta":
            assert event["index"] == open_index, "delta after block_stop or for wrong block"
            if event["delta"]["type"] == "input_json_delta":
                blocks[open_index]["arguments"] += event["delta"]["partial_json"]
        elif kind == "content_block_stop":
            assert event["index"] == open_index
            open_index = None
    assert open_index is None
    tools = [b for b in blocks.values() if b["type"] == "tool_use"]
    assert len(tools) == len(expected)
    assert len({b["id"] for b in tools}) == len(tools)
    assert {b["name"]: json.loads(b["arguments"] or "{}") for b in tools} == expected
    assert sum(event["type"] == "message_stop" for event in events) == 1


def _parallel_chunks(*, combined_headers=True, reverse=False, repeat_ids=False):
    headers = [
        {"index": 0, "id": "call_a", "function": {"name": "first", "arguments": ""}},
        {"index": 1, "id": "call_b", "function": {"name": "second", "arguments": ""}},
    ]
    objects = ([_chunk({"tool_calls": headers})] if combined_headers else
               [_chunk({"tool_calls": [header]}) for header in headers])
    order = [1, 0] if reverse else [0, 1]
    for fragments in (("{\"a\":", "{\"b\":"), ("1}", "2}")):
        calls = []
        for index in order:
            call = {"index": index, "function": {"arguments": fragments[index]}}
            if repeat_ids:
                call["id"] = headers[index]["id"]
            calls.append(call)
        objects.append(_chunk({"tool_calls": calls}))
    objects.append(_chunk({}, "tool_calls"))
    return objects


@pytest.mark.parametrize("combined_headers", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("repeat_ids", [False, True])
def test_parallel_tool_fragments_are_isolated_by_index(combined_headers, reverse, repeat_ids):
    translator = AnthropicStreamTranslator("offline")
    frames = []
    for obj in _parallel_chunks(combined_headers=combined_headers, reverse=reverse,
                                repeat_ids=repeat_ids):
        frames.extend(translator.feed(obj))
    frames.extend(translator.finish())
    _assert_tool_blocks(_parse_sse("".join(frames)), {"first": {"a": 1}, "second": {"b": 2}})
    assert translator.finish() == []


def test_tool_index_without_id_preserves_distinct_generated_ids():
    translator = AnthropicStreamTranslator("offline")
    frames = translator.feed(_chunk({"tool_calls": [
        {"index": 0, "function": {"name": "first", "arguments": "{\"a\":"}},
        {"index": 1, "function": {"name": "second", "arguments": "{\"b\":"}},
    ]}))
    frames += translator.feed(_chunk({"tool_calls": [
        {"index": 1, "function": {"arguments": "2}"}},
        {"index": 0, "function": {"arguments": "1}"}},
    ]}))
    frames += translator.finish()
    _assert_tool_blocks(_parse_sse("".join(frames)), {"first": {"a": 1}, "second": {"b": 2}})


def test_tool_interrupted_by_reasoning_keeps_one_valid_block():
    translator = AnthropicStreamTranslator("offline")
    frames = translator.feed(_chunk({"tool_calls": [
        {"index": 0, "id": "call_a", "function": {"name": "first", "arguments": "{\"a\":"}},
    ]}))
    # Keep the first tool streaming; only interleaved blocks need deferral.
    assert any(e["type"] == "content_block_start" for e in _parse_sse("".join(frames)))
    frames += translator.feed(_chunk({"reasoning_content": "offline reasoning"}))
    frames += translator.feed(_chunk({"tool_calls": [
        {"index": 0, "function": {"arguments": "1}"}},
    ]}))
    frames += translator.finish()
    events = _parse_sse("".join(frames))
    _assert_tool_blocks(events, {"first": {"a": 1}})
    assert any(e.get("delta", {}).get("thinking") == "offline reasoning" for e in events)


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    cfg = mc._normalize({})
    monkeypatch.setattr(mc, "load", lambda *a, **kw: cfg)
    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(gw, "_STICKY", OrderedDict())
    key = {"id": "key-offline", "name": "offline", "enabled": 1, "models": [], "accounts": []}
    calls, picks, usage = [], [], []

    def chat(payload):
        calls.append(dict(payload))
        return {"model": payload.get("model") or "adapter-default", "choices": [
            {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"},
        ]}

    def stream(payload):
        result = chat(payload)
        yield from _frames([{"model": result["model"], **_chunk({"content": "ok"}, "stop")}])

    account = SimpleNamespace(
        account={"id": "account-offline", "name": "offline", "provider": "deepseek"},
        client=SimpleNamespace(chat_completion=chat, stream_chat_completion=stream),
        mark_ok=lambda: None, mark_bad=lambda *a, **kw: None,
    )

    def pick(model, **kw):
        picks.append(model)
        return account

    store = SimpleNamespace(
        find_key=lambda value: key if value == "offline-key" else None,
        touch_key=lambda _: None, log_usage=lambda **row: usage.append(row),
    )
    registry = SimpleNamespace(
        pick=pick, pick_by_id=lambda _: account,
        note_auth_ok=lambda _: None, note_auth_failure=lambda _: None,
    )
    router = gw.create_gateway_router(store, registry, logging.getLogger("plugin-gateway-offline"))
    app = FastAPI()

    @app.middleware("http")
    async def requested_model_header(request, call_next):
        response = await call_next(request)
        model = getattr(request.state, "requested_model", "")
        if model and response.status_code != 200:
            safe_model = gw._safe_model_header(model)
            if safe_model is not None:
                response.headers["X-WebAI2API-Model"] = safe_model
        return response

    app.include_router(router)
    with TestClient(app) as client:
        yield SimpleNamespace(
            cfg=cfg, key=key, calls=calls, picks=picks, usage=usage,
            account=account, client=client, router=router,
            headers={"Authorization": "Bearer offline-key"},
        )


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("missing", ["absent", "empty", "null", "whitespace"])
def test_default_model_reaches_adapter_conv_headers_and_usage(service, endpoint, stream, missing):
    h = service
    expected = "deepseek-configured-default"
    h.cfg["models"][expected] = mc._new_model_entry("deepseek", expected)
    h.cfg["platforms"]["deepseek"]["default_model"] = expected
    h.key["models"] = [expected]
    payload = {"messages": [{"role": "user", "content": "offline"}], "stream": stream}
    if missing != "absent":
        payload["model"] = {"empty": "", "null": None, "whitespace": "  "}[missing]
    response = h.client.post(endpoint, headers=h.headers, json=payload)
    assert response.status_code == 200, response.text
    assert h.calls[-1]["model"] == h.picks[-1] == expected
    assert response.headers["X-WebAI2API-Model"] == expected
    assert h.usage[-1]["model"] == h.usage[-1]["model_effective"] == expected
    implicit_conv = h.calls[-1]["_wapi_conv_key"]
    explicit = h.client.post(endpoint, headers=h.headers, json={**payload, "model": expected})
    assert explicit.status_code == 200
    assert h.calls[-1]["_wapi_conv_key"] == implicit_conv
    if stream:
        events = _parse_sse(response.text)
        models = [event["model"] for event in events if "model" in event]
        models += [event["message"]["model"] for event in events if "message" in event]
        assert models and set(models) == {expected}
    else:
        assert response.json()["model"] == expected


def test_anthropic_default_preserves_actual_deepseek_thinking(service):
    h = service
    response = h.client.post("/v1/messages", headers=h.headers,
                             json={"messages": [{"role": "user", "content": "offline"}]})
    assert response.status_code == 200
    resolved = _resolve_model_and_type(h.calls[-1], SimpleNamespace(default_model="different-default"))
    assert resolved == ("deepseek-v4.1-flash", "default", True)


def test_messages_endpoint_keeps_parallel_tool_blocks_valid(service):
    h = service
    h.account.client.stream_chat_completion = lambda _: _frames(_parallel_chunks())
    response = h.client.post("/v1/messages", headers=h.headers, json={
        "model": "deepseek-v4.1-flash", "stream": True,
        "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 200
    _assert_tool_blocks(_parse_sse(response.text), {"first": {"a": 1}, "second": {"b": 2}})
    assert "[DONE]" not in response.text


def _direct_request(h, endpoint, body, *, key="offline-key", content_length=None, chunk_size=32):
    chunks = [body[i:i + chunk_size] for i in range(0, len(body), chunk_size)] or [b""]
    pulled = []
    headers = [(b"content-type", b"application/json")]
    if key is not None:
        headers.append((b"authorization", ("Bearer " + key).encode()))
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))

    async def receive():
        index = len(pulled)
        pulled.append(chunks[index])
        return {"type": "http.request", "body": chunks[index], "more_body": index + 1 < len(chunks)}

    request = Request({"type": "http", "method": "POST", "path": endpoint,
                       "headers": headers, "state": {}}, receive)
    handler = next(r.endpoint for r in h.router.routes if r.path == endpoint)
    return asyncio.run(handler(request)), request, pulled


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("declared", [None, 8, "invalid"])
def test_actual_bytes_limit_rejects_chunked_or_underreported_body(service, monkeypatch, endpoint, declared):
    monkeypatch.setattr(gw, "MAX_BODY_BYTES", 64)
    raw = json.dumps({"model": "m", "messages": [{"role": "user", "content": "x" * 200}]}).encode()
    response, _, pulled = _direct_request(service, endpoint, raw, content_length=declared)
    assert response.status_code == 413
    assert response.headers["X-Webai-Reason"] == "request_too_large"
    assert len(pulled) == 3, "stop receiving at the first chunk that crosses the limit"
    assert service.calls == service.usage == []
    if endpoint == "/v1/messages":
        assert json.loads(response.body)["type"] == "error"


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("key", [None, "invalid-key", "offline-key"])
def test_declared_oversize_preserves_auth_priority_without_receiving(service, monkeypatch, endpoint, key):
    monkeypatch.setattr(gw, "MAX_BODY_BYTES", 64)
    response, request, pulled = _direct_request(service, endpoint, b"x" * 256,
                                               key=key, content_length=256)
    assert response.status_code == (413 if key == "offline-key" else 401)
    assert pulled == []
    assert request.state.requested_model == gw._default_model()
    assert service.calls == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("key", [None, "invalid-key"])
def test_unauthenticated_chunked_body_is_bounded_before_401(service, monkeypatch, endpoint, key):
    monkeypatch.setattr(gw, "MAX_BODY_BYTES", 64)
    response, request, pulled = _direct_request(service, endpoint, b"x" * 256, key=key)
    assert response.status_code == 401
    assert pulled == [], "authentication failures must never read a request body"
    assert request.state.requested_model == gw._default_model()
    assert service.calls == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("key", [None, "invalid-key"])
def test_small_unauthenticated_body_uses_default_model_header_without_parsing(service, endpoint, key):
    headers = {} if key is None else {"Authorization": "Bearer " + key}
    response = service.client.post(endpoint, headers=headers, json={
        "model": "small-offline-model", "messages": [{"role": "user", "content": "hi"}],
    })
    assert response.status_code == 401
    assert response.headers["X-WebAI2API-Model"] == gw._default_model()
    assert service.calls == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("at_limit", [False, True])
def test_body_limit_counts_utf8_bytes_and_accepts_exact_boundary(service, monkeypatch, endpoint, at_limit):
    raw = json.dumps({"model": "m", "messages": [{"role": "user", "content": "中文" * 8}]},
                     ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr(gw, "MAX_BODY_BYTES", len(raw) if at_limit else len(raw) - 1)
    response, _, _ = _direct_request(service, endpoint, raw)
    assert response.status_code == (200 if at_limit else 413)
    assert len(service.calls) == int(at_limit)


@pytest.mark.parametrize("value,expected", [
    ("model/v1:fast", "model/v1:fast"),
    ("caf\u00e9", "caf\u00e9"),
    ("m" * 512, "m" * 512),
    ("m" * 513, None),
    ("", None), (None, None), ({"model": "m"}, None),
    ("m\r\nInjected: yes", None), ("m\ttab", None),
    ("m\x00nul", None), ("m\x7fdel", None), ("m\x85c1", None),
    ("\u81ea\u5b9a\u4e49\u6a21\u578b", None),
])
def test_safe_model_header_is_bounded_latin1_without_controls(value, expected):
    assert gw._safe_model_header(value) == expected


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("model", ["\u81ea\u5b9a\u4e49\u6a21\u578b", "m\r\nInjected: yes", "m\x85c1", "m" * 513])
def test_unsafe_header_model_remains_valid_json_payload_without_500(service, endpoint, stream, model):
    response = service.client.post(endpoint, headers=service.headers, json={
        "model": model, "stream": stream, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 200
    assert service.calls[-1]["model"] == model
    assert "X-WebAI2API-Model" not in response.headers
    if not stream:
        assert response.json()["model"] == model


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_authenticated_model_error_omits_unsafe_header(service, endpoint):
    model = "\u81ea\u5b9a\u4e49\u6a21\u578b"
    service.key["models"] = ["allowed"]
    response = service.client.post(endpoint, headers=service.headers, json={
        "model": model, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 403
    assert response.headers["X-Webai-Reason"] == "key_model_denied"
    assert "X-WebAI2API-Model" not in response.headers
    assert service.calls == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_authenticated_error_keeps_safe_requested_model(service, endpoint):
    service.key["models"] = ["allowed"]
    response = service.client.post(endpoint, headers=service.headers, json={
        "model": "requested-model", "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 403
    assert response.headers["X-WebAI2API-Model"] == "requested-model"
