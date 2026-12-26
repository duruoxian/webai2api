"""Kimi 的真实开流次数、空白重试与单发契约。所有 Connect 帧均在内存中构造。"""
from __future__ import annotations

import io
import json
import logging
import struct

import pytest

from webai2api.adapters.base import AttemptBudget, AttemptBudgetExhausted, ToolResponseError
from webai2api.adapters.kimi.client import KimiError, KimiWebClient
from webai2api.adapters.kimi.config import KimiConfig


TOOLS = [{"type": "function", "function": {
    "name": "lookup", "parameters": {
        "type": "object", "required": ["key"],
        "properties": {"key": {"type": "string"}, "limit": {"type": "integer"}},
    },
}}]
CALL = '<<<TOOL_CALL>>>{"name":"lookup","arguments":{"key":"item"}}'
PARTIAL = '<<<TOOL_CALL>>>{"name":"lookup","arguments":{"limit":1}}'


def _frame(data, flag=0):
    encoded = json.dumps(data).encode()
    return struct.pack(">BI", flag, len(encoded)) + encoded


def _reply(text="", *, done=True):
    frames = _frame({"chat": {"id": "room"}})
    frames += _frame({"message": {"role": "assistant", "id": "a1"}})
    frames += _frame({"op": "set", "block": {"id": "b", "text": {"content": text}}})
    return frames + (_frame({"done": {}}) if done else b"")


INVALID_MODEL = _frame({"error": {"code": "invalid_argument", "message": "model"}}, 2)


class _Response(io.BytesIO):
    drained = False

    def read(self, size=-1):
        if size < 0:
            self.drained = True
        return super().read(size)


class _Interrupted(_Response):
    def read(self, size=-1):
        chunk = super().read(size)
        if not chunk:
            raise TimeoutError("read timeout")
        return chunk


def _client(*script):
    c = KimiWebClient(KimiConfig(anti_rate_limit_enabled=False), logging.getLogger(__name__))
    c._valid_token = lambda force=False: ""
    c.bodies = []
    c.responses = []

    def open_chat(body, *_):
        c.bodies.append(body)
        if len(c.bodies) > len(script):
            pytest.fail("unexpected extra generation")
        result = script[len(c.bodies) - 1]
        if isinstance(result, Exception):
            raise result
        response = result if isinstance(result, _Response) else _Response(result)
        c.responses.append(response)
        return io.BytesIO(), response

    c._open_chat = open_chat
    return c


def _request(total=5, single=False, **extra):
    return {"model": "kimi-k2.8", "messages": [{"role": "user", "content": "查找项目摘要"}],
            "_wapi_attempt_budget": AttemptBudget(total), "_wapi_single_send": single, **extra}


def _run(client, request, stream):
    if stream:
        chunks = list(client.stream_chat_completion(request))
        assert chunks.count("data: [DONE]\n\n") == 1
        return [json.loads(s[6:]) for s in chunks if s.startswith("data: {")]
    return [client.chat_completion(request)]


def _parts(rows):
    return [choice.get("delta", choice.get("message"))
            for row in rows for choice in row.get("choices", [])]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("first,extra,reason", [
    (_reply(), {}, "empty_response"),
    (KimiError("HTTP 401"), {}, "upstream_auth"),
    (INVALID_MODEL, {}, "invalid_argument"),
    (_reply("部分", done=False), {}, "continuation"),
    (_reply("请稍等"), {"tools": TOOLS, "tool_choice": "required"}, "tool_required"),
    (_reply(PARTIAL), {"tools": TOOLS, "tool_choice": "required"}, "tool_incomplete"),
])
def test_every_open_counts_once(stream, first, extra, reason):
    c = _client(first, _reply(CALL if extra else "完成"))
    req = _request(**extra)
    rows = _run(c, req, stream)
    assert not any(row.get("error") for row in rows)
    budget = req["_wapi_attempt_budget"]
    assert len(c.bodies) == budget.attempts == c.risk_stats()["upstream_requests"] == 2
    assert budget.retry_reasons == [reason]
    assert all(r.closed and not r.drained for r in c.responses)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("total", [1, 5])
@pytest.mark.parametrize("first,expected", [
    (KimiError("HTTP 401"), "401"), (KimiError("HTTP 403"), "403"),
    (KimiError("HTTP 429"), "429"), (INVALID_MODEL, "invalid_argument"),
])
def test_single_send_propagates_rejection(stream, total, first, expected):
    c = _client(first)
    req = _request(total, single=True)
    with pytest.raises(KimiError, match=expected):
        _run(c, req, stream)
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1


@pytest.mark.parametrize("stream", [False, True])
def test_single_send_rejects_wrong_named_tool(stream):
    c = _client(_reply(CALL))
    tools = [*TOOLS, {"type": "function", "function": {"name": "list_all"}}]
    req = _request(1, single=True, tools=tools,
                   tool_choice={"type": "function", "function": {"name": "list_all"}})
    with pytest.raises(ToolResponseError, match="工具"):
        _run(c, req, stream)
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1
    assert c.risk_stats()["cache_size"] == 0


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("single,total", [(True, 5), (False, 1)])
def test_no_empty_replay_when_single_or_no_remaining_budget(stream, single, total):
    c = _client(_reply())
    req = _request(total, single, tools=TOOLS)
    rows = _run(c, req, stream)
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1
    assert not any(p.get("content") or p.get("tool_calls") for p in _parts(rows))
    if stream:
        assert rows[-1]["error"]["reason"] == "empty_response"


@pytest.mark.parametrize("stream", [False, True])
def test_single_send_never_continues_partial_output(stream):
    c = _client(_reply("已完成第一部分", done=False))
    req = _request(single=True)
    rows = _run(c, req, stream)
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1
    assert rows[-1]["choices"][0]["finish_reason"] == "length"
    assert "".join(p.get("content") or "" for p in _parts(rows)) == "已完成第一部分"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("cache", [False, True])
@pytest.mark.parametrize("first,required", [(_reply("等待"), True), (_reply(PARTIAL), True),
                                           (_reply(PARTIAL), False), (_reply(CALL, done=False), False)])
def test_single_send_rejects_invalid_tools_without_repair(stream, first, required, cache):
    c = _client(first)
    c.config.session_cache_enabled = cache
    req = _request(single=True, tools=TOOLS, tool_choice="required" if required else "auto")
    with pytest.raises(ToolResponseError, match="工具") as fault:
        _run(c, req, stream)
    assert fault.value.code == "tool_required_error" and fault.value.status_code == 422
    assert c.risk_stats()["cache_size"] == 0
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("text", ["", "保留已经收到的正文"])
def test_interruption_does_not_erase_text_or_obscure_network_failure(stream, text):
    c = _client(_Interrupted(_reply(text, done=False)))
    req = _request(1, single=True, tools=TOOLS)
    if text:
        rows = _run(c, req, stream)
        assert rows[-1]["choices"][0]["finish_reason"] == "length"
        assert "".join(p.get("content") or "" for p in _parts(rows)) == text
    else:
        with pytest.raises(TimeoutError, match="read timeout"):
            _run(c, req, stream)
    assert c.responses[0].closed
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1


@pytest.mark.parametrize("stream", [False, True])
def test_single_send_valid_required_call_passes_once(stream):
    c = _client(_reply(CALL))
    req = _request(1, single=True, tools=TOOLS, tool_choice="required")
    rows = _run(c, req, stream)
    calls = [call for part in _parts(rows) for call in part.get("tool_calls", [])]
    assert len(calls) == 1 and calls[0]["function"]["name"] == "lookup"
    assert rows[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1


@pytest.mark.parametrize("stream", [False, True])
def test_preparation_failure_is_not_a_sent_request(stream):
    c = _client()
    req = _request(1, single=True)

    def fail(*args, **kwargs):
        raise KimiError("preparation failed")

    c._valid_token = fail
    with pytest.raises(KimiError, match="preparation failed"):
        _run(c, req, stream)
    assert c.risk_stats()["upstream_requests"] == req["_wapi_attempt_budget"].attempts == 0
    assert not c.bodies


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("first,extra", [
    (KimiError("HTTP 401"), {}), (INVALID_MODEL, {}),
    (_reply("部分", done=False), {}),
    (_reply("等待"), {"tools": TOOLS, "tool_choice": "required"}),
])
def test_retries_respect_exhausted_budget(stream, first, extra):
    c = _client(first)
    req = _request(total=1, **extra)
    with pytest.raises(AttemptBudgetExhausted):
        _run(c, req, stream)
    assert len(c.bodies) == req["_wapi_attempt_budget"].attempts == 1


@pytest.mark.parametrize("stream", [False, True])
def test_empty_forced_reply_retry_keeps_original_task(stream):
    c = _client(_reply(), _reply(CALL))
    req = _request(tools=TOOLS, tool_choice="required")
    rows = _run(c, req, stream)
    assert any(p.get("tool_calls") for p in _parts(rows))
    assert len(c.bodies) == 2
    assert "查找项目摘要" in c.bodies[1]["message"]["blocks"][0]["text"]["content"]


def test_close_during_stream_does_not_drain_response():
    c = _client(_reply("中途"))
    req = _request()
    events = c.stream_chat_completion(req)
    next(events)
    assert "中途" in next(events)
    events.close()
    assert len(c.responses) == 1 and c.responses[0].closed and not c.responses[0].drained
