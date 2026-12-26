"""P4 W-01..W-10: all upstreams are in-memory iterators, never real sites."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from webai2api import gateway as gw
from webai2api.anthropic_adapter import AnthropicStreamTranslator
from webai2api.errors import request_id_context
from webai2api.store import Store
from webai2api.stream_terminal import (
    DONE, AnthropicTerminalObserver, OpenAITerminalGuard,
    split_sse_events, terminal_counters,
)


def _data(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


TEXT = _data({"choices": [{"delta": {"content": "hello"}}]})
STOP = _data({"choices": [{"delta": {}, "finish_reason": "stop"}]})


def test_splitter_is_same_function_object():
    assert gw._split_sse_events is split_sse_events
    assert split_sse_events(b'data: {"a":1}\r\n\r\ndata: [DONE]\n\n') == [
        'data: {"a":1}', 'data: [DONE]']


@pytest.mark.parametrize("finish", ["stop", "tool_calls", "length"])
def test_missing_done_appends_exactly_once(finish):
    guard = OpenAITerminalGuard()
    source = TEXT + _data({"choices": [{"delta": {}, "finish_reason": finish}]})
    guard.observe(source)
    assert guard.at_eof() == [DONE]
    assert guard.at_eof() == guard.at_error("late") == []
    assert guard.synthesized == 1 and guard.terminated


@pytest.mark.parametrize("chunks", [[DONE], ["data: [DO", "NE]\n\n"], [b"data: [DONE]\r\n\r\n"]])
def test_done_observed_even_when_split_or_bytes(chunks):
    guard = OpenAITerminalGuard()
    for chunk in chunks:
        guard.observe(chunk)
    assert guard.done_seen == 1
    assert guard.at_eof() == guard.at_error("late") == []
    assert guard.synthesized == 0


def test_repeat_and_post_done_events_are_observed_not_rewritten():
    guard = OpenAITerminalGuard()
    chunks = [TEXT, DONE, DONE, ": keepalive\n\n", TEXT]
    for chunk in chunks:
        guard.observe(chunk)
    assert guard.done_seen == 2 and guard.done_repeated == 1
    assert guard.post_done_events == 1
    assert guard.at_eof() == []


def test_inband_error_suppresses_all_synthesized_tails():
    guard = OpenAITerminalGuard()
    guard.observe(TEXT)
    guard.observe(_data({"error": {"message": "quota"}}))
    guard.mark_in_band_error()  # idempotent when gateway also identifies it
    assert guard.error_terminated and guard.terminated
    assert guard.at_eof() == guard.at_error("later failure") == []


def test_error_tail_has_reason_request_id_no_code_and_one_done():
    guard = OpenAITerminalGuard()
    tails = guard.at_error("safe message", reason="upstream_timeout", request_id="req-1")
    assert len(tails) == 2 and tails[-1] == DONE
    assert json.loads(tails[0][5:])["error"] == {
        "message": "safe message", "type": "upstream_error",
        "reason": "upstream_timeout", "request_id": "req-1",
    }
    assert guard.at_error("again") == guard.at_eof() == []


def test_four_terminal_counters_increment_once(caplog):
    before = terminal_counters()
    with caplog.at_level(logging.WARNING, logger="webai2api.stream_terminal"):
        a = OpenAITerminalGuard(provider="fake", model="m")
        a.at_eof()
        b = OpenAITerminalGuard()
        b.observe(DONE + DONE + TEXT)
        c = OpenAITerminalGuard()
        c.mark_in_band_error()
    for name in ("synthesized", "done_repeated", "post_done_events", "error_terminated"):
        assert terminal_counters()["terminal." + name] == before["terminal." + name] + 1
        assert "terminal." + name in caplog.text


@pytest.mark.parametrize("prefix", [False, True])
def test_anthropic_error_never_closes_blocks(prefix):
    tr = AnthropicStreamTranslator("m")
    frames = tr.feed({"choices": [{"delta": {"content": "hi"}}]}) if prefix else []
    frames += tr.feed({"error": {"message": "safe", "reason": "quota_exhausted"}})
    assert tr.finish() == tr.finish() == []
    before = tr.after_finish_frames
    assert tr.feed({"choices": [{"delta": {"content": "late"}}]}) == []
    # Error termination is distinct from finish; after_finish_frames only tracks
    # choices after a normal message_stop terminal.
    assert tr.after_finish_frames == before == 0
    names = [f.splitlines()[0][7:] for f in frames]
    assert names[0] == "message_start" and names[-1] == "error"
    assert not {"message_stop", "message_delta", "content_block_stop"}.intersection(names)
    assert '"reason": "quota_exhausted"' in frames[-1]


def test_anthropic_finish_idempotent_and_late_frame_counted():
    tr = AnthropicStreamTranslator("m")
    tr.feed({"choices": [{"delta": {"content": "hi"}}]})
    tails = tr.finish()
    assert [s.splitlines()[0] for s in tails] == [
        "event: content_block_stop", "event: message_delta", "event: message_stop"]
    assert tr.finish() == []
    assert tr.feed({"choices": [{"delta": {"content": "late"}}]}) == []
    assert tr.after_finish_frames == 1 and tr.terminal.after_finish_frames == 1


def test_anthropic_observer_is_observation_only():
    observer = AnthropicTerminalObserver()
    assert observer.observe({"type": "message_stop"}) is None
    observer.observe({"type": "content_block_delta"})
    assert observer.terminated and observer.after_finish_frames == 1


@pytest.fixture
def harness(tmp_path):
    made = []

    def make(chunks, *, boom=None):
        store = Store(tmp_path / f"{len(made)}.db")
        key = store.add_key("offline")["key"]
        ac = SimpleNamespace(account={"id": "a", "name": "offline", "provider": "fake"})
        ac.bad = []
        ac.mark_ok = lambda: None
        ac.mark_bad = lambda *a, **kw: ac.bad.append((a, kw))
        def stream(payload):
            yield from chunks
            if boom:
                raise boom
        ac.client = SimpleNamespace(stream_chat_completion=stream)
        reg = SimpleNamespace(
            pick=lambda *a, **kw: ac, pick_by_id=lambda *a: ac,
            note_auth_ok=lambda *a: None, note_auth_failure=lambda *a: None,
        )
        router = gw.create_gateway_router(store, reg, logging.getLogger("terminal-test"))
        app = FastAPI()

        @app.middleware("http")
        async def _test_request_id(request, call_next):
            request_id = request.headers.get("x-request-id", "")
            request.state.request_id = request_id
            token = request_id_context.set(request_id)
            try:
                response = await call_next(request)
                if request_id:
                    response.headers["X-Request-Id"] = request_id
                return response
            finally:
                request_id_context.reset(token)

        app.include_router(router)
        client = TestClient(app)
        payload = {"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
        made.append(store)
        return SimpleNamespace(store=store, key=key, ac=ac, router=router, client=client,
                               payload=payload, headers={"Authorization": "Bearer " + key})
    yield make
    for store in made:
        store.close()


@pytest.mark.parametrize("chunks,done_count", [([TEXT, STOP], 1), ([TEXT, STOP, DONE], 1),
                                             ([TEXT, DONE, DONE], 2)])
def test_gateway_preserves_prefix_and_only_appends_missing_done(harness, chunks, done_count):
    h = harness(chunks)
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.status_code == 200
    assert r.text == "".join(chunks) + (DONE if DONE not in chunks else "")
    assert r.text.count("data: [DONE]") == done_count
    assert h.store.recent_usage()[0]["attempts"] == 1
    assert h.store.recent_usage()[0]["retry_reasons"] == "[]"


def test_gateway_prefix_exception_applies_failure_once(harness):
    h = harness([TEXT], boom=RuntimeError("timeout secret-token"))
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.text.startswith(TEXT) and r.text.endswith(DONE)
    assert r.text.count("data: [DONE]") == 1 and len(h.ac.bad) == 1
    assert '"reason": "upstream_timeout"' in r.text and "secret-token" not in r.text


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize(("delta", "finish", "valid"), [
    ({"reasoning_content": "draft"}, "stop", False),
    ({"content": " \t\n"}, "length", False),
    ({}, "stop", False),
    ({"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}, "tool_calls", False),
    ({"tool_calls": [{"index": 0, "function": {"name": "read", "arguments": "{}"}}]}, "tool_calls", True),
    ({"content": "answer"}, "stop", True),
])
def test_stream_accounting_requires_visible_text_or_named_tool(harness, monkeypatch, path, delta, finish, valid):
    smoke = Mock()
    monkeypatch.setattr("webai2api.catalog_sync.mark_model_smoke_passed", smoke)
    frame = _data({"choices": [{"delta": delta, "finish_reason": finish}],
                   "usage": {"prompt_tokens": 2, "completion_tokens": 5, "total_tokens": 7}})
    chunks = [frame[:12], frame[12:] + DONE]
    h = harness(chunks)
    response = h.client.post(path, json=h.payload, headers=h.headers)
    assert response.status_code == 200
    if path == "/v1/messages":
        assert response.text.count("event: message_stop") == 1
        assert "[DONE]" not in response.text and "event: error" not in response.text
    else:
        assert response.text == "".join(chunks)
    row, = h.store.recent_usage()
    assert row["status"] == ("ok" if valid else "error:empty_response")
    assert row["error_code"] == ("" if valid else "empty_response")
    assert row["completion_tokens"] == 5 and row["attempts"] == 1
    assert not h.ac.bad and smoke.call_count == int(valid)


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
def test_stream_accounts_for_unterminated_final_data_line(harness, monkeypatch, path):
    smoke = Mock()
    monkeypatch.setattr("webai2api.catalog_sync.mark_model_smoke_passed", smoke)
    last = _data({"choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}],
                  "usage": {"completion_tokens": 9}})
    chunks = [_data({"choices": [{"delta": {"reasoning_content": "draft"}}]}), last.rstrip()]
    h = harness(chunks)
    response = h.client.post(path, json=h.payload, headers=h.headers)
    if path == "/v1/messages":
        assert "answer" in response.text and response.text.count("event: message_stop") == 1
    else:
        assert response.text == chunks[0] + last + DONE
    row, = h.store.recent_usage()
    assert row["status"] == "ok" and row["completion_tokens"] == 9
    smoke.assert_called_once()


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize("provider", ["fake", "kimi"])
def test_nonstream_reasoning_alone_is_not_a_success(harness, monkeypatch, path, provider):
    smoke = Mock()
    monkeypatch.setattr("webai2api.catalog_sync.mark_model_smoke_passed", smoke)
    h = harness([])
    h.ac.account["provider"] = provider
    h.ac.client.chat_completion = Mock(return_value={
        "choices": [{"message": {"content": "", "reasoning_content": "draft"}, "finish_reason": "stop"}],
        "usage": {"completion_tokens": 5},
    })
    response = h.client.post(path, json={**h.payload, "stream": False}, headers=h.headers)
    if provider == "kimi":
        assert response.status_code == 422
        assert response.headers["x-webai-reason"] == "empty_response"
        assert gw._KIMI_EMPTY_REPLY in response.text
    else:
        assert response.status_code == 200
    row, = h.store.recent_usage()
    assert row["status"] == "error:empty_response" and row["error_code"] == "empty_response"
    assert row["completion_tokens"] == 5
    h.ac.client.chat_completion.assert_called_once()
    smoke.assert_not_called()


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize("ending", ["\n\n", ""])
@pytest.mark.parametrize("attempts", [0, 2])
def test_kimi_empty_error_before_payload_stops_without_retry(harness, path, ending, attempts):
    error = _data({"error": {"message": "changed wording", "reason": "empty_response"}}).rstrip() + ending
    h = harness([])
    h.ac.account["provider"] = "kimi"
    h.ac.client.uses_shared_attempt_budget = True

    def stream(payload):
        for _ in range(attempts):
            payload["_wapi_attempt_budget"].take("empty_response")
        yield _data({"choices": [{"delta": {"role": "assistant"}}]})
        yield error[:13]
        yield error[13:]

    h.ac.client.stream_chat_completion = Mock(side_effect=stream)
    response = h.client.post(path, json=h.payload, headers=h.headers)
    assert response.status_code == 422
    assert response.headers["x-webai-reason"] == "empty_response"
    assert gw._KIMI_EMPTY_REPLY in response.text
    row, = h.store.recent_usage()
    assert row["status"] == "error:empty_response" and row["error_code"] == "empty_response"
    assert row["attempts"] == max(1, attempts) and not h.ac.bad
    h.ac.client.stream_chat_completion.assert_called_once()


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize("delta", [{"reasoning_content": "draft"}, {"content": "<think>draft</think>"}])
def test_kimi_empty_error_after_thought_does_not_penalize_account(harness, monkeypatch, path, delta):
    smoke = Mock()
    monkeypatch.setattr("webai2api.catalog_sync.mark_model_smoke_passed", smoke)
    thought = _data({"choices": [{"delta": delta}], "usage": {"completion_tokens": 7}})
    error = _data({"error": {"message": "changed wording", "reason": "empty_response"}})
    h = harness([thought, error, DONE])
    h.ac.account["provider"] = "kimi"
    response = h.client.post(path, json=h.payload, headers=h.headers)
    assert response.status_code == 200 and "empty_response" in response.text
    if path == "/v1/messages":
        assert response.text.count("event: error") == 1 and "event: message_stop" not in response.text
    else:
        assert response.text == thought + error + DONE
    row, = h.store.recent_usage()
    assert row["status"] == "error:empty_response" and row["error_code"] == "empty_response"
    assert row["completion_tokens"] == 7 and row["attempts"] == 1 and not h.ac.bad
    smoke.assert_not_called()


@pytest.mark.parametrize(("provider", "reason"), [("fake", "empty_response"), ("kimi", "other")])
def test_kimi_empty_error_requires_both_provider_and_reason(harness, provider, reason):
    error = _data({"error": {"message": gw._KIMI_EMPTY_REPLY, "reason": reason}})
    h = harness([_data({"choices": [{"delta": {"reasoning_content": "draft"}}]}), error, DONE])
    h.ac.account["provider"] = provider
    response = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert response.status_code == 200 and error in response.text
    assert h.store.recent_usage()[0]["status"] == "error:upstream_stream"
    assert len(h.ac.bad) == 1


def test_anthropic_preserves_multibyte_deltas_split_between_chunks(harness):
    body = (_data({"choices": [{"delta": {"reasoning_content": "思考"}}]})
            + _data({"choices": [{"delta": {"content": "好。"}}]}) + STOP + DONE).encode()
    a, b = body.index("思".encode()) + 1, body.index("好".encode()) + 2
    h = harness([body[:a], body[a:b], body[b:]])
    response = h.client.post("/v1/messages", json=h.payload, headers=h.headers)
    assert response.status_code == 200 and "�" not in response.text
    assert "思考" in response.text and "好。" in response.text
    assert response.text.count("event: message_stop") == 1


def test_stream_error_uses_request_id_after_middleware_returns(harness):
    h = harness([TEXT], boom=RuntimeError("timeout"))
    r = h.client.post("/v1/chat/completions", json=h.payload,
                      headers={**h.headers, "X-Request-Id": "stream-req"})
    assert r.headers["X-Request-Id"] == "stream-req"
    assert '"request_id": "stream-req"' in r.text


def test_gateway_done_then_exception_no_penalty_or_extra_bytes(harness):
    chunks = [TEXT, DONE]
    h = harness(chunks, boom=RuntimeError("timeout"))
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.text == "".join(chunks) and h.ac.bad == []
    assert h.store.recent_usage()[0]["status"] == "error:post_done"


def test_terminal_order_is_preserved_inside_one_chunk(harness):
    inband = _data({"error": {"message": "quota"}})
    h1 = harness([TEXT, DONE + inband])
    r1 = h1.client.post("/v1/chat/completions", json=h1.payload, headers=h1.headers)
    assert r1.text.endswith(DONE + inband) and h1.ac.bad == []
    h2 = harness([TEXT, inband + DONE])
    r2 = h2.client.post("/v1/chat/completions", json=h2.payload, headers=h2.headers)
    assert r2.text.endswith(inband + DONE) and len(h2.ac.bad) == 1


def test_gateway_inband_error_no_done(harness):
    chunks = [TEXT, _data({"error": {"message": "quota"}})]
    h = harness(chunks)
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.text == "".join(chunks) and "[DONE]" not in r.text
    assert len(h.ac.bad) == 1
    assert h.store.recent_usage()[0]["status"] == "error:upstream_stream"


# ── 跨 chunk 终止观察（P4 审计分片 A1）──────────────────────────────
# 上游把一条 SSE 事件拆进多个 chunk 时，逐 chunk 调 split 会把半帧当
# 完整事件（final=True），导致 DONE 观察不到 → EOF 再补一条。网关必须
# 维护跨 chunk 行缓冲，只有流真正结束（_DONE 哨兵/异常分支）才 flush。

@pytest.mark.parametrize("chunks", [
    [TEXT + "data: [DO", "NE]\n\n"],
    [TEXT + "data: [D", "ON", "E]\n\n"],
])
def test_gateway_split_done_across_chunks_is_observed_once(harness, chunks):
    h = harness(chunks)
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.status_code == 200
    # 逐字节透传：既不丢半帧，也不在 EOF 补第二条 DONE。
    assert r.text == "".join(chunks)
    assert r.text.count("data: [DONE]") == 1
    assert h.store.recent_usage()[0]["attempts"] == 1


def test_gateway_split_inband_error_across_chunks_terminates_without_done(harness):
    inband = 'data: {"error": {"message": "quota"}}'
    chunks = [TEXT + inband[:15], inband[15:] + "\n\n"]
    h = harness(chunks)
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.text == "".join(chunks) and "[DONE]" not in r.text
    assert len(h.ac.bad) == 1
    assert h.store.recent_usage()[0]["status"] == "error:upstream_stream"


def test_gateway_split_done_then_exception_is_post_done(harness):
    chunks = [TEXT + "data: [DO", "NE]\n\n"]
    h = harness(chunks, boom=RuntimeError("timeout"))
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    # DONE 已在第二个 chunk 拼完整并观察到：异常不得再补帧、不得惩罚账号。
    assert r.text == "".join(chunks)
    assert h.ac.bad == []
    assert h.store.recent_usage()[0]["status"] == "error:post_done"


@pytest.mark.parametrize("error", [False, True])
def test_anthropic_endpoint_never_exposes_done(harness, error):
    h = harness([TEXT], boom=RuntimeError("quota") if error else None)
    r = h.client.post("/v1/messages", json=h.payload, headers=h.headers)
    assert r.status_code == 200 and "[DONE]" not in r.text
    if error:
        assert "event: error" in r.text
        assert all("event: " + name not in r.text for name in
                   ("message_stop", "message_delta", "content_block_stop"))
    else:
        assert r.text.count("event: message_stop") == 1


def _request(h):
    raw = json.dumps(h.payload).encode()
    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}
    return Request({"type": "http", "method": "POST", "path": "/v1/chat/completions",
                    "headers": [(b"authorization", ("Bearer " + h.key).encode())],
                    "state": {"request_id": "cancel-test"}}, receive)


@pytest.mark.parametrize("cancel_kind", ["close", "cancel"])
def test_cancel_has_zero_terminal_frames_and_cancelled_usage(harness, cancel_kind):
    h = harness([TEXT])
    logged = threading.Event()
    original = h.store.log_usage
    def record(**kw):
        original(**kw)
        logged.set()
    h.store.log_usage = record
    async def scenario():
        endpoint = next(r.endpoint for r in h.router.routes if r.path == "/v1/chat/completions")
        resp = await endpoint(_request(h))
        body = resp.body_iterator
        first = await anext(body)
        assert first == TEXT
        if cancel_kind == "close":
            await body.aclose()
        else:
            # Throw at the suspended yield: same branch as an awaited cancellation.
            with pytest.raises(asyncio.CancelledError):
                await body.athrow(asyncio.CancelledError())
        assert "[DONE]" not in first and '"error"' not in first
    asyncio.run(scenario())
    assert logged.wait(2), "cancel usage background write did not complete"
    assert h.store.recent_usage()[0]["status"] == "cancelled"


def test_anthropic_inner_abort_no_synthetic_stop(harness, monkeypatch):
    h = harness([TEXT])
    before = terminal_counters()["anthropic.stream_aborted"]
    async def broken(_):
        yield TEXT.strip()
        raise RuntimeError("inner aborted")
    monkeypatch.setattr(gw, "_iter_sse_lines", broken)
    async def scenario():
        endpoint = next(r.endpoint for r in h.router.routes if r.path == "/v1/messages")
        resp = await endpoint(_request(h))
        frames = []
        with pytest.raises(RuntimeError, match="inner aborted"):
            async for frame in resp.body_iterator:
                frames.append(frame)
        return "".join(frames)
    text = asyncio.run(scenario())
    assert "event: message_start" in text
    assert all("event: " + name not in text for name in
               ("message_stop", "message_delta", "content_block_stop", "error"))
    assert terminal_counters()["anthropic.stream_aborted"] == before + 1


def test_keepalive_budget_counts_once_without_changing_prefix(monkeypatch):
    monkeypatch.setattr(gw, "_KEEPALIVE_BUDGET", 3)
    before = terminal_counters()["keepalive_only"]
    prefix = [": keepalive\n\n"] * 3
    assert gw._take_until_content(iter(prefix + [TEXT]), limit=1) == prefix
    assert terminal_counters()["keepalive_only"] == before + 1
