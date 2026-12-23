"""Gateway-owner regressions: fake keys/accounts, no login or external I/O.

Validate message containers and the shapes consumed by the protocol bridges,
not provider-specific capabilities or complete upstream JSON schemas. Preserve
legacy text parts, object function arguments, image placeholders and empty text.
"""
from __future__ import annotations

import json
import logging
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import gateway as gw
from webai2api.anthropic_adapter import AnthropicStreamTranslator


CHAT = "/v1/chat/completions"
MESSAGES = "/v1/messages"
MODELS = "/v1/models"
MODEL = "offline-visible-a"
ENDPOINTS = (CHAT, MESSAGES)
USER = {"role": "user", "content": "offline"}


def _data(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _chunk(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _events(text):
    return [json.loads(line[5:]) for line in text.splitlines()
            if line.startswith("data:") and line[5:].strip() != "[DONE]"]


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    monkeypatch.setattr(gw, "_STICKY", OrderedDict())
    key = {"id": "offline-key-id", "name": "offline", "enabled": 1,
           "models": [], "accounts": []}
    calls, picks, usage, catalog_reads, failures = [], [], [], [], []
    catalog = [{"id": MODEL, "object": "model"},
               {"id": "offline-visible-b", "object": "model"}]

    def chat(payload):
        calls.append(dict(payload))
        return {"model": payload.get("model") or MODEL, "choices": [
            {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"},
        ], "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}

    def stream(payload):
        chat(payload)
        yield _data(_chunk({"content": "ok"}, "stop"))
        yield "data: [DONE]\n\n"

    account = SimpleNamespace(
        account={"id": "offline-account", "name": "offline", "provider": "fake"},
        client=SimpleNamespace(chat_completion=chat, stream_chat_completion=stream),
        mark_ok=lambda: None, mark_bad=lambda *a, **kw: failures.append((a, kw)),
    )

    def pick(model, **kwargs):
        picks.append((model, kwargs))
        return account

    def model_catalog():
        catalog_reads.append(True)
        return list(catalog)

    store = SimpleNamespace(
        find_key=lambda value: key if value == "offline-key" else None,
        touch_key=lambda _: None, log_usage=lambda **row: usage.append(row),
    )
    registry = SimpleNamespace(
        pick=pick, pick_by_id=lambda _: account, model_catalog=model_catalog,
        note_auth_ok=lambda _: None, note_auth_failure=lambda _: None,
    )
    app = FastAPI()
    app.include_router(gw.create_gateway_router(store, registry, logging.getLogger("gateway-owner-offline")))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield SimpleNamespace(key=key, calls=calls, picks=picks, usage=usage,
                              catalog=catalog, catalog_reads=catalog_reads,
                              failures=failures, account=account, client=client,
                              headers={"Authorization": "Bearer offline-key"})


@pytest.mark.parametrize("endpoint", (MODELS, CHAT, MESSAGES))
@pytest.mark.parametrize("header", ("Authorization", "x-api-key", "api-key"))
@pytest.mark.parametrize("enabled", (0, False, None))
def test_disabled_key_rejected_before_catalog_or_generation(service, endpoint, header, enabled):
    service.key["enabled"] = enabled
    value = "Bearer offline-key" if header == "Authorization" else "offline-key"
    if endpoint == MODELS:
        response = service.client.get(endpoint, headers={header: value})
    else:
        response = service.client.post(endpoint, headers={header: value},
                                       json={"model": MODEL, "messages": [USER]})
    assert response.status_code == 403, response.text
    assert response.json()["error"]["type"] == "permission_error"
    if endpoint == MESSAGES:
        assert response.json()["type"] == "error"
    assert service.catalog_reads == service.calls == service.picks == service.usage == []
    assert MODEL not in response.text and "offline-key" not in response.text


@pytest.mark.parametrize("endpoint", (MODELS, CHAT, MESSAGES))
@pytest.mark.parametrize("key", (None, "not-a-key"))
def test_missing_or_invalid_key_is_401_without_catalog_disclosure(service, endpoint, key):
    headers = {} if key is None else {"x-api-key": key}
    if endpoint == MODELS:
        response = service.client.get(endpoint, headers=headers)
    else:
        response = service.client.post(endpoint, headers=headers,
                                       json={"model": MODEL, "messages": [USER]})
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"
    if endpoint == MESSAGES:
        assert response.json()["type"] == "error"
    assert service.catalog_reads == service.calls == service.picks == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("key,expected", ((None, 401), ("not-a-key", 401), ("offline-key", 403)))
def test_key_rejection_precedes_malformed_anthropic_bridge(service, endpoint, key, expected):
    service.key["enabled"] = 0
    headers = {} if key is None else {"x-api-key": key}
    response = service.client.post(endpoint, headers=headers, content="not JSON")
    assert response.status_code == expected
    if endpoint == MESSAGES:
        assert response.json()["type"] == "error"
    assert service.calls == service.picks == service.usage == []


@pytest.mark.parametrize("scope,expected", (([], [MODEL, "offline-visible-b"]),
    (["  OFFLINE-VISIBLE-A  "], [MODEL]), (["missing-model"], []), ([" "], []), ([""], [])))
def test_catalog_and_generation_share_restrictive_model_scope(service, scope, expected):
    service.key["models"] = scope
    listing = service.client.get(MODELS, headers=service.headers)
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["data"]] == expected
    for endpoint in ENDPOINTS:
        for model in (MODEL, "offline-visible-b"):
            response = service.client.post(endpoint, headers=service.headers,
                                           json={"model": model, "messages": [USER]})
            assert response.status_code == (200 if model in expected else 403), response.text
            if response.status_code == 403 and endpoint == MESSAGES:
                assert response.json()["type"] == "error"


def test_catalog_does_not_expand_account_scope_or_unavailable_models(service):
    service.key["accounts"] = ["offline-account"]
    service.key["models"] = [MODEL, "unavailable-model"]
    listing = service.client.get(MODELS, headers=service.headers)
    assert [item["id"] for item in listing.json()["data"]] == [MODEL]
    response = service.client.post(CHAT, headers=service.headers, json={"model": MODEL, "messages": [USER]})
    assert response.status_code == 200
    assert service.picks[-1][1]["allowed"] == {"offline-account"}
    denied = service.client.post(CHAT, headers={**service.headers, "x-account-id": "other-account"},
                                  json={"model": MODEL, "messages": [USER]})
    assert denied.status_code == 403
    assert "offline-account" not in listing.text and "offline-key" not in listing.text


@pytest.mark.parametrize("stream", (False, True))
@pytest.mark.parametrize("field,expected", [
    ({}, "缺少 messages 字段"),
    ({"messages": None}, "messages 必须为非空消息数组"),
    ({"messages": []}, "messages 必须为非空消息数组"),
    ({"messages": "invalid"}, "messages 必须为非空消息数组"),
    ({"messages": {}}, "messages 必须为非空消息数组"),
    ({"messages": 1}, "messages 必须为非空消息数组"),
])
def test_anthropic_missing_messages_preserves_legacy_contract_without_upstream(service, stream, field, expected):
    response = service.client.post(MESSAGES, headers=service.headers,
        json={"model": MODEL, "max_tokens": 16, "stream": stream, **field})
    assert response.status_code == 400
    assert response.json() == {"type": "error", "error": {
        "type": "invalid_request_error", "message": expected,
    }}
    assert service.calls == service.picks == service.usage == []


BAD_MESSAGES = [None, [], "hello", 1, True, {"role": "user", "content": "x"},
    ["hello"], [1], [None], [USER, "bad"], [{}], [{"content": "x"}],
    [{"role": None, "content": "x"}], [{"role": 3, "content": "x"}],
    [{"role": [], "content": "x"}], [{"role": "", "content": "x"}],
    [{"role": "unknown", "content": "x"}], [{"role": "user"}],
    [{"role": "user", "content": 1}], [{"role": "user", "content": {"text": "x"}}],
    [{"role": "user", "content": [1]}], [{"role": "user", "content": [None]}],
    [{"role": "user", "content": [{"type": "text", "text": 7}]}],
]


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("stream", (False, True))
@pytest.mark.parametrize("messages", BAD_MESSAGES)
def test_invalid_message_structure_is_400_before_picking(service, endpoint, stream, messages):
    response = service.client.post(endpoint, headers=service.headers,
        json={"model": MODEL, "stream": stream, "messages": messages})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["type"] == "invalid_request_error"
    if endpoint == MESSAGES:
        assert response.json()["type"] == "error"
    assert "text/event-stream" not in response.headers.get("content-type", "")
    assert service.calls == service.picks == service.usage == []


@pytest.mark.parametrize("message", [
    {"role": "assistant", "tool_calls": "bad"},
    {"role": "assistant", "tool_calls": [1]},
    {"role": "assistant", "tool_calls": [{"function": "bad"}]},
    {"role": "assistant", "tool_calls": [{"function": {"name": "f", "arguments": 1}}]},
    {"role": "assistant", "function_call": "bad"},
    {"role": "tool", "content": "x", "tool_call_id": {}},
    {"role": "function", "content": "x", "name": []},
])
def test_malformed_openai_tool_shapes_do_not_reach_fingerprint(service, message):
    response = service.client.post(CHAT, headers=service.headers,
                                   json={"model": MODEL, "messages": [message, USER]})
    assert response.status_code == 400, response.text
    assert service.calls == service.picks == []


@pytest.mark.parametrize("block", [
    "bad", {}, {"type": []}, {"type": "text", "text": {}},
    {"type": "tool_result", "tool_use_id": [], "content": "x"},
    {"type": "tool_result", "tool_use_id": "call_a", "content": [{"type": "text", "text": 1}]},
    {"type": "image", "source": "bad"},
])
def test_malformed_anthropic_blocks_are_400_not_silent_bridge_loss(service, block):
    response = service.client.post(MESSAGES, headers=service.headers,
        json={"model": MODEL, "messages": [{"role": "user", "content": [block]}]})
    assert response.status_code == 400, response.text
    assert response.json()["type"] == "error"
    assert service.calls == service.picks == []


@pytest.mark.parametrize("messages", [
    [{"role": "system", "content": "x"}, USER],
    [{"role": "assistant", "content": [{"type": "tool_use", "name": [], "input": {}}]}],
    [{"role": "assistant", "content": [{"type": "tool_use", "name": "f", "input": "bad"}]}],
])
def test_anthropic_roles_and_tool_use_shapes_are_validated(service, messages):
    response = service.client.post(MESSAGES, headers=service.headers,
                                   json={"model": MODEL, "messages": messages})
    assert response.status_code == 400, response.text
    assert service.calls == service.picks == []


@pytest.mark.parametrize("messages", [
    [USER], [{"role": "user", "content": ""}],
    [{"role": "developer", "content": "rules"}, USER],
    [{"role": "user", "content": ["legacy text", {"type": "text", "text": "typed"}]}],
    [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}],
    [USER, {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_a", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_a", "content": "result"}],
    [USER, {"role": "assistant", "function_call": {"name": "f", "arguments": {"x": 1}}},
        {"role": "function", "name": "f", "content": "result"}],
])
@pytest.mark.parametrize("stream", (False, True))
def test_valid_openai_text_image_and_tool_messages_remain_compatible(service, messages, stream):
    response = service.client.post(CHAT, headers=service.headers,
                                   json={"model": MODEL, "messages": messages, "stream": stream})
    assert response.status_code == 200, response.text
    assert service.calls[-1]["messages"] == messages


@pytest.mark.parametrize("content", ["text", "", [], [{"type": "text", "text": "hello"}],
    [{"type": "image", "source": {"type": "base64", "data": "AA=="}}],
    [{"type": "document", "source": {"type": "text", "data": "document"}}],
])
@pytest.mark.parametrize("stream", (False, True))
def test_valid_anthropic_content_blocks_remain_compatible(service, content, stream):
    response = service.client.post(MESSAGES, headers=service.headers, json={
        "model": MODEL, "system": [{"type": "text", "text": "rules"}],
        "messages": [{"role": "user", "content": content}], "stream": stream,
    })
    assert response.status_code == 200, response.text
    assert service.calls[-1]["messages"][0] == {"role": "system", "content": "rules"}
    assert any(message["role"] == "user" for message in service.calls[-1]["messages"])


@pytest.mark.parametrize("stream", (False, True))
def test_anthropic_tool_history_and_thinking_blocks_remain_compatible(service, stream):
    response = service.client.post(MESSAGES, headers=service.headers, json={
        "model": MODEL, "stream": stream, "messages": [USER,
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "reasoning", "signature": "opaque"},
                {"type": "tool_use", "id": "call_a", "name": "f", "input": {"x": 1}},
            ]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_a",
                "content": [{"type": "text", "text": "result"}]}]},
        ],
    })
    assert response.status_code == 200, response.text
    history = service.calls[-1]["messages"]
    tool = next(m for m in history if m["role"] == "tool")
    assert tool == {"role": "tool", "tool_call_id": "call_a", "content": "result"}
    assistant = next(m for m in history if m["role"] == "assistant")
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"x": 1}


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("fragmented", (False, True))
def test_combined_precontent_error_frames_return_normal_http_failure(service, endpoint, fragmented):
    frames = _data(_chunk({"role": "assistant"})) + _data({"error": {"message": "HTTP 429 offline"}})
    boundary = frames.index('"message"') + 3
    chunks = [frames[:boundary], frames[boundary:]] if fragmented else [frames]
    service.account.client.stream_chat_completion = lambda _: iter(chunks)
    response = service.client.post(endpoint, headers={**service.headers, "x-account-id": "offline-account"},
        json={"model": MODEL, "messages": [USER], "stream": True})
    assert response.status_code == 429, response.text
    assert "text/event-stream" not in response.headers.get("content-type", "")
    if endpoint == MESSAGES:
        assert response.json()["type"] == "error"
        assert response.json()["error"]["type"] == "rate_limit_error"


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_stream_inband_failure_does_not_synthesize_success_terminal(service, endpoint):
    service.account.client.stream_chat_completion = lambda _: iter([
        _data(_chunk({"content": "prefix"})), _data({"error": {"message": "offline failure"}}),
    ])
    response = service.client.post(endpoint, headers=service.headers,
        json={"model": MODEL, "messages": [USER], "stream": True})
    assert response.status_code == 200
    assert "[DONE]" not in response.text and '"finish_reason": "stop"' not in response.text
    if endpoint == MESSAGES:
        assert "event: error" in response.text
        assert all("event: " + kind not in response.text
                   for kind in ("message_stop", "message_delta", "content_block_stop"))
    assert service.usage[-1]["status"] == "error:upstream_stream"


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("error", [RuntimeError("private-upstream-detail"), TypeError("private-upstream-detail")])
def test_http_error_does_not_disclose_raw_upstream_or_internal_details(service, endpoint, error):
    def fail(_):
        raise error
    service.account.client.chat_completion = fail
    response = service.client.post(endpoint, headers={**service.headers, "x-account-id": "offline-account"},
        json={"model": MODEL, "messages": [USER]})
    assert response.status_code == (500 if isinstance(error, TypeError) else 502)
    assert "private-upstream-detail" not in response.text


def test_parallel_tool_arguments_remain_isolated_and_finish_is_idempotent():
    translator = AnthropicStreamTranslator("offline")
    frames = []
    for delta in [
        {"tool_calls": [
            {"index": 0, "id": "call_a", "function": {"name": "first", "arguments": '{"a":'}},
            {"index": 1, "id": "call_b", "function": {"name": "second", "arguments": '{"b":'}},
        ]},
        {"reasoning_content": "interleaved"},
        {"tool_calls": [
            {"index": 1, "function": {"arguments": "2}"}},
            {"index": 0, "function": {"arguments": "1}"}},
        ]},
    ]:
        frames += translator.feed(_chunk(delta))
    frames += translator.finish()
    blocks, active = {}, None
    for event in _events("".join(frames)):
        if event["type"] == "content_block_start":
            assert active is None
            active = event["index"]
            blocks[active] = {**event["content_block"], "arguments": ""}
        elif event["type"] == "content_block_delta":
            assert active == event["index"]
            if event["delta"]["type"] == "input_json_delta":
                blocks[active]["arguments"] += event["delta"]["partial_json"]
        elif event["type"] == "content_block_stop":
            assert active == event["index"]
            active = None
    assert active is None
    assert {b["name"]: json.loads(b["arguments"]) for b in blocks.values()
            if b["type"] == "tool_use"} == {"first": {"a": 1}, "second": {"b": 2}}
    assert translator.finish() == []
    assert translator.feed(_chunk({"content": "late"})) == []


@pytest.mark.parametrize("terminal", ([], [_data(_chunk({}, "stop"))],
    ["data: [DONE]\n\n"], ["data: [DO", "NE]\n\n"],
    [b"data: [DO", b"NE]\n\n"]))
def test_normal_eof_appends_only_missing_done_without_fake_finish(service, terminal):
    prefix = _data(_chunk({"content": "prefix"}))
    chunks = [prefix, *terminal]
    service.account.client.stream_chat_completion = lambda _: iter(chunks)
    response = service.client.post(CHAT, headers=service.headers,
        json={"model": MODEL, "messages": [USER], "stream": True})
    expected = "".join(part.decode() if isinstance(part, bytes) else part for part in chunks)
    if "data: [DONE]" not in expected:
        expected += "data: [DONE]\n\n"
    assert response.status_code == 200
    assert response.text == expected
    assert response.text.count("data: [DONE]") == 1


@pytest.mark.parametrize("terminal", (["data: [DONE]\n\n"], ["data: [DO", "NE]\n\n"]))
def test_exception_after_done_has_no_extra_error_frames_or_account_penalty(service, terminal):
    chunks = [_data(_chunk({"content": "prefix"})), *terminal]
    def stream(_):
        yield from chunks
        raise RuntimeError("timeout private-upstream-detail")
    service.account.client.stream_chat_completion = stream
    response = service.client.post(CHAT, headers=service.headers,
        json={"model": MODEL, "messages": [USER], "stream": True})
    assert response.status_code == 200
    assert response.text == "".join(chunks)
    assert service.failures == []
    assert service.usage[-1]["status"] == "error:post_done"


@pytest.mark.parametrize("as_bytes", (False, True))
@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_split_inband_error_has_no_synthetic_terminal_and_marks_failure_once(service, as_bytes, endpoint):
    prefix = _data(_chunk({"content": "prefix"}))
    error = _data({"error": {"message": "额度 offline failure"}})
    raw = error.encode() if as_bytes else error
    boundary = raw.index("额".encode()) + 1 if as_bytes else 17
    chunks = [prefix, raw[:boundary], raw[boundary:]]
    service.account.client.stream_chat_completion = lambda _: iter(chunks)
    response = service.client.post(endpoint, headers=service.headers,
        json={"model": MODEL, "messages": [USER], "stream": True})
    assert response.status_code == 200
    assert "[DONE]" not in response.text
    if endpoint == MESSAGES:
        assert "event: error" in response.text and "event: message_stop" not in response.text
    assert len(service.failures) == 1
    assert service.usage[-1]["status"] == "error:upstream_stream"


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_exception_after_inband_error_does_not_add_terminal_frames(service, endpoint):
    prefix = _data(_chunk({"content": "prefix"}))
    error = _data({"error": {"message": "offline failure"}})
    def stream(_):
        yield prefix
        yield error
        raise RuntimeError("timeout private-upstream-detail")
    service.account.client.stream_chat_completion = stream
    response = service.client.post(endpoint, headers=service.headers,
        json={"model": MODEL, "messages": [USER], "stream": True})
    assert response.status_code == 200
    assert "[DONE]" not in response.text and "private-upstream-detail" not in response.text
    assert len(service.failures) == 1
    if endpoint == MESSAGES:
        assert response.text.count("event: error") == 1
        assert "event: message_stop" not in response.text
