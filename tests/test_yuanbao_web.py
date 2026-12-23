"""Yuanbao P5 serving adapter / browser bridge offline contracts (no upstream)."""
from __future__ import annotations

import copy
import json
import os
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from webai2api import credential_mode
from webai2api.adapters.yuanbao import web_client as yuanbao_web_client
from webai2api.adapters.yuanbao.config import YuanbaoWebConfig
from webai2api.adapters.yuanbao.web_client import YuanbaoWebClient, YuanbaoWebError
from webai2api.browser_session import state as relay_state
from webai2api.browser_session.drivers.base import DriverUnavailable, NotSupported
from webai2api.browser_session.drivers.yuanbao import YuanbaoDriver
from webai2api.browser_session.runtime import ProcessState, SessionRuntime
from webai2api.store import Store

TOKEN = "yuanbao-relay-token-" + "u" * 28


class _Gate:
    def __init__(self):
        self.event = threading.Event()


class _RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, status, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        srv = self.server
        if srv.require_token and self.headers.get("X-Relay-Token") != TOKEN:
            self._json(401, {"error": "unauthorized"})
            return
        if self.path.startswith("/health"):
            self._json(200, {"ok": True, "logged_in": True, "page_build": "test-build"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        srv = self.server
        if srv.require_token and self.headers.get("X-Relay-Token") != TOKEN:
            self._json(401, {"error": "unauthorized"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        srv.received.append((self.path, body))
        if self.path == "/stop":
            self._json(200, {"ok": True, "status": "stopped"})
            return
        if self.path != "/chat":
            self._json(404, {"error": "not found"})
            return
        if srv.fail_status:
            self._json(srv.fail_status, {"error": srv.fail_error, "code": srv.fail_code})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if srv.raw_body is not None:
            self.wfile.write(srv.raw_body)
            self.wfile.flush()
            return
        try:
            for typ, data in srv.events:
                if srv.gate is not None:
                    srv.gate.event.wait(5)
                event = {"type": typ, **data}
                self.wfile.write(("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "win32")
    # Catalog/default edits belong to another workstream. These transport tests
    # use a complete in-memory profile and never inspect the user's catalog.
    def internal_spec(model):
        if model != "hy4-flash":
            return SimpleNamespace(chat_model_id="", model_literal="", support_functions=())
        return SimpleNamespace(
            id="", chat_model_id="", model_literal="offline-model-literal",
            parent_model_id="offline-family", support_functions=(), mode_type=None,
            modes={"low": {
                "chat_model_id": "offline-chat-quick", "mode_type": 1, "support_functions": [],
            }},
        )

    monkeypatch.setattr(yuanbao_web_client.models_config, "internal_spec", internal_spec)
    return tmp_path


@pytest.fixture
def relay():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RelayHandler)
    server.require_token = True
    server.events = [("delta", {"content": "你好"}), ("done", {"finish": "stop"})]
    server.received = []
    server.fail_status = 0
    server.fail_error = ""
    server.fail_code = ""
    server.gate = None
    server.raw_body = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def make_client(server, **kwargs):
    cfg = YuanbaoWebConfig(account_id="acc-yb", **kwargs)
    client = YuanbaoWebClient(cfg)
    client._relay_port = server.server_address[1]
    client._relay_token = lambda: TOKEN
    return client


def payload(**overrides):
    base = {
        "model": "hy4-flash",
        "messages": [{"role": "user", "content": "你好"}],
        "stream": True,
        "_wapi_request_id": "req-1",
        "_wapi_conv_key": "conv-1",
    }
    base.update(overrides)
    return base


def parse_chunks(chunks):
    out = []
    for raw in chunks:
        if raw.startswith("data: {"):
            out.append(json.loads(raw[6:].strip()))
    return out


def test_nonstream_and_stream_basic_content(relay):
    client = make_client(relay)
    out = client.chat_completion(payload(stream=False))
    assert out["choices"][0]["message"]["content"] == "你好"
    assert out["choices"][0]["finish_reason"] == "stop"

    stream_frames = list(client.stream_chat_completion(payload()))
    chunks = parse_chunks(stream_frames)
    content = "".join(
        c["choices"][0]["delta"].get("content", "") for c in chunks if c.get("choices")
    )
    assert content == "你好"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert stream_frames.count("data: [DONE]\n\n") == 1
    sent = json.loads(json.dumps(relay.received[0][1], ensure_ascii=False))
    assert sent["model"] == {
        "chat_model_id": "offline-chat-quick",
        "parent_model_id": "offline-family",
        "model_literal": "offline-model-literal",
        "support_functions": [],
    }
    assert sent["prompt"] == "你好"
    assert sent["conv_key"] == "conv-1"
    assert sent["req_id"] == "req-1"


def test_reasoning_and_length_finish(relay):
    relay.events = [
        ("reasoning", {"content": "想想"}),
        ("delta", {"content": "答案"}),
        ("done", {"finish": "length"}),
    ]
    client = make_client(relay)
    out = client.chat_completion(payload(stream=False))
    msg = out["choices"][0]["message"]
    assert msg["content"] == "答案" and msg["reasoning_content"] == "想想"
    assert out["choices"][0]["finish_reason"] == "length"
    chunks = parse_chunks(client.stream_chat_completion(payload()))
    assert any(c["choices"][0]["delta"].get("reasoning_content") == "想想" for c in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"


def test_tool_call_marker_parsed_stream_and_nonstream(relay):
    tool_text = (
        "先看一下。<tool_call>"
        '{"name": "Read", "arguments": {"filePath": "D:\\\\study\\\\a.txt"}}'
        "</tool_call>"
    )
    relay.events = [
        ("delta", {"content": "先看一下。<tool_"}),
        ("delta", {"content": tool_text[len("先看一下。<tool_"):]}),
        ("done", {"finish": "stop"}),
    ]
    tools = [{
        "type": "function",
        "function": {
            "name": "Read",
            "description": "read a file",
            "parameters": {
                "type": "object",
                "properties": {"filePath": {"type": "string"}},
                "required": ["filePath"],
            },
        },
    }]
    client = make_client(relay)
    out = client.chat_completion(payload(stream=False, tools=tools))
    msg = out["choices"][0]["message"]
    assert out["choices"][0]["finish_reason"] == "tool_calls"
    assert msg["tool_calls"][0]["function"]["name"] == "Read"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"])["filePath"] == r"D:\study\a.txt"

    chunks = parse_chunks(client.stream_chat_completion(payload(tools=tools)))
    text = "".join(
        c["choices"][0]["delta"].get("content", "") for c in chunks if c.get("choices")
    )
    assert "先看一下。" in text
    assert "<tool_call>" not in text
    calls = []
    for c in chunks:
        if not c.get("choices"):
            continue
        for tc in c["choices"][0]["delta"].get("tool_calls") or []:
            calls.append(tc)
    assert calls and calls[0]["function"]["name"] == "Read"
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    sent = relay.received[-1][1]
    assert "Read" in sent["prompt"] and "filePath" in sent["prompt"]


def test_stream_message_busy_and_relay_errors(relay):
    relay.fail_status = 409
    relay.fail_error = "session_busy"
    relay.fail_code = "session_busy"
    client = make_client(relay)
    from webai2api.adapters.base import SessionBusyError

    with pytest.raises(SessionBusyError):
        list(client.stream_chat_completion(payload()))

    relay.fail_status = 401
    relay.fail_error = "元宝登录已失效，请在 Magpie 里重新登录该账号"
    relay.fail_code = "login_required"
    with pytest.raises(YuanbaoWebError) as caught:
        client.chat_completion(payload(stream=False))
    assert "登录已失效" in str(caught.value)


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize(
    "events", [[], [("delta", {"content": "partial"})]],
    ids=["immediate-eof", "delta-then-eof"],
)
def test_relay_eof_without_done_is_incomplete(relay, stream, events):
    relay.events = events
    client = make_client(relay)
    if not stream:
        with pytest.raises(YuanbaoWebError) as caught:
            client.chat_completion(payload(stream=False))
    else:
        emitted = []
        with pytest.raises(YuanbaoWebError) as caught:
            for frame in client.stream_chat_completion(payload()):
                emitted.append(frame)
        chunks = parse_chunks(emitted)
        content = "".join(
            c["choices"][0]["delta"].get("content", "")
            for c in chunks if c.get("choices")
        )
        assert content == ("partial" if events else "")
        assert not any(
            c.get("choices") and c["choices"][0].get("finish_reason") is not None
            for c in chunks
        )
        assert "data: [DONE]\n\n" not in emitted
    assert caught.value.status_code == 502
    assert caught.value.code == "upstream_incomplete"
    assert "done" in str(caught.value)


@pytest.mark.parametrize(
    "raw_body",
    [
        (
            b'data: {"type":"delta","content":"partial"}\n\n'
            b'data: {"type":"done","finish":"stop"}'
        ),
        (
            b'data: {"type":"delta","content":"partial"}\n\n'
            b'data: {"type":"done","finish":"stop"}\n'
        ),
    ],
    ids=["done-without-final-newline", "done-line-without-blank-delimiter"],
)
@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
def test_raw_unterminated_done_is_incomplete(relay, raw_body, stream):
    relay.raw_body = raw_body
    client = make_client(relay)
    if not stream:
        with pytest.raises(YuanbaoWebError) as caught:
            client.chat_completion(payload(stream=False))
    else:
        emitted = []
        with pytest.raises(YuanbaoWebError) as caught:
            for frame in client.stream_chat_completion(payload()):
                emitted.append(frame)
        chunks = parse_chunks(emitted)
        content = "".join(
            c["choices"][0]["delta"].get("content", "")
            for c in chunks if c.get("choices")
        )
        assert content == "partial"
        assert not any(
            c.get("choices") and c["choices"][0].get("finish_reason") is not None
            for c in chunks
        )
        assert "data: [DONE]\n\n" not in emitted
    assert caught.value.status_code == 502
    assert caught.value.code == "upstream_incomplete"


def test_http_error_response_closed_when_read_raises(monkeypatch):
    class _BrokenResponse:
        closed = False

        def read(self):
            raise OSError("read failed")

        def close(self):
            self.closed = True

    response = _BrokenResponse()
    error = urllib.error.HTTPError(
        "http://127.0.0.1/chat", 500, "internal error", {}, response
    )

    def raise_http_error(*args, **kwargs):
        raise error

    monkeypatch.setattr(yuanbao_web_client.urllib.request, "urlopen", raise_http_error)
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="acc-yb"))
    client._relay_port = 1
    client._relay_token = lambda: TOKEN
    with pytest.raises(YuanbaoWebError) as caught:
        list(client._relay_events(payload()))
    assert response.closed
    assert caught.value.status_code == 500


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
def test_relay_event_error_raises(relay, stream):
    relay.events = [(
        "error", {
            "message": "元宝登录已失效，请在 Magpie 里重新登录该账号",
            "status": 401,
            "code": "login_required",
        },
    )]
    client = make_client(relay)
    if not stream:
        with pytest.raises(YuanbaoWebError) as caught:
            client.chat_completion(payload(stream=False))
    else:
        emitted = []
        with pytest.raises(YuanbaoWebError) as caught:
            for frame in client.stream_chat_completion(payload()):
                emitted.append(frame)
        assert "data: [DONE]\n\n" not in emitted
    assert "登录已失效" in str(caught.value)
    assert caught.value.status_code == 401
    assert caught.value.code == "login_required"


def _mode_spec(**overrides):
    return SimpleNamespace(**{
        "id": "", "chat_model_id": "", "model_literal": "offline-mode-literal",
        "parent_model_id": "offline-family", "support_functions": (), "mode_type": None,
        "modes": {
            "low": {"chat_model_id": "offline-quick", "support_functions": ["offline-fast"], "mode_type": 1},
            "high": {"chat_model_id": "offline-thinking", "support_functions": ["offline-think"], "mode_type": 2},
        },
        **overrides,
    })


@pytest.mark.parametrize("effort,wire_id,functions", [
    (None, "offline-quick", ["offline-fast"]),
    ("low", "offline-quick", ["offline-fast"]),
    ("high", "offline-thinking", ["offline-think"]),
])
@pytest.mark.parametrize("model", ["ds", "hy4-flash"])
def test_reasoning_effort_selects_configured_mode_without_inventing_wire_fields(
    monkeypatch, model, effort, wire_id, functions,
):
    spec = _mode_spec()
    original = copy.deepcopy(spec)
    monkeypatch.setattr(yuanbao_web_client.models_config, "internal_spec", lambda _: spec)
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-modes"))
    body = client._relay_body(payload(model=model, reasoning_effort=effort))
    assert body["model"] == {
        "chat_model_id": wire_id, "model_literal": "offline-mode-literal",
        "parent_model_id": "offline-family", "support_functions": functions,
    }
    assert "mode_type" not in body and "modeType" not in body
    assert spec == original


@pytest.mark.parametrize("effort", ["medium", "minimal", "max", False])
def test_mode_selection_rejects_unsupported_effort(monkeypatch, effort):
    monkeypatch.setattr(yuanbao_web_client.models_config, "internal_spec", lambda _: _mode_spec())
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-modes"))
    with pytest.raises(YuanbaoWebError) as caught:
        client._relay_body(payload(model="ds", reasoning_effort=effort))
    assert caught.value.code == "unsupported_reasoning_effort"
    assert caught.value.status_code == 400


@pytest.mark.parametrize("effort", [None, "high"])
def test_expert_mode_is_fixed_and_has_no_quick_variant(monkeypatch, effort):
    monkeypatch.setattr(yuanbao_web_client.models_config, "internal_spec", lambda _: _mode_spec(
        chat_model_id="offline-expert", mode_type=3, modes={},
    ))
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-modes"))
    assert client._relay_body(payload(model="hy4", reasoning_effort=effort))["model"] == {
        "chat_model_id": "offline-expert", "model_literal": "offline-mode-literal",
        "parent_model_id": "offline-family", "support_functions": [],
    }


@pytest.mark.parametrize("effort", ["low", "medium"])
def test_expert_mode_rejects_invalid_lower_gear(monkeypatch, effort):
    monkeypatch.setattr(yuanbao_web_client.models_config, "internal_spec", lambda _: _mode_spec(
        chat_model_id="offline-expert", mode_type=3, modes={},
    ))
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-modes"))
    with pytest.raises(YuanbaoWebError) as caught:
        client._relay_body(payload(model="hy4", reasoning_effort=effort))
    assert caught.value.code == "unsupported_reasoning_effort"
    assert caught.value.status_code == 400


@pytest.mark.parametrize("high", [
    None, {}, {"chat_model_id": "offline-only-id"},
    {"chat_model_id": "offline-thinking", "support_functions": [None], "mode_type": 2},
])
def test_incomplete_mode_profile_is_unmapped_not_silently_downgraded(monkeypatch, high):
    spec = _mode_spec(chat_model_id="must-not-use-legacy")
    spec.modes["high"] = high
    monkeypatch.setattr(yuanbao_web_client.models_config, "internal_spec", lambda _: spec)
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-modes"))
    with pytest.raises(YuanbaoWebError) as caught:
        client._relay_body(payload(model="ds", reasoning_effort="high"))
    assert caught.value.code == "model_unmapped"
    assert caught.value.status_code == 400


def test_model_without_internal_mapping_fails_closed(relay, tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    client = make_client(relay)
    with pytest.raises(YuanbaoWebError) as caught:
        client.chat_completion(payload(model="unknown-model", stream=False))
    assert caught.value.code == "model_unmapped"
    assert relay.received == []


def test_abort_posts_stop_with_relay_token(relay):
    client = make_client(relay)
    result = client.abort("req-1")
    assert result["status"] == "stopped"
    assert relay.received[-1] == ("/stop", {"req_id": "req-1"})


# ── Tool constraints, bounded repair and per-request cancellation ──


def _read_tools():
    return [{
        "type": "function",
        "function": {
            "name": "Read",
            "parameters": {
                "type": "object",
                "properties": {"filePath": {"type": "string"}},
                "required": ["filePath"],
            },
        },
    }]


def _tool_reply(name="Read", arguments=None):
    args = {"filePath": "offline.txt"} if arguments is None else arguments
    return "<tool_call>" + json.dumps({"name": name, "arguments": args}) + "</tool_call>"


def _scripted_client(monkeypatch, replies):
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-tools"))
    attempts = []
    closed = []

    def events(request):
        index = len(attempts)
        attempts.append(copy.deepcopy(request))
        assert index < len(replies), "tool repair exceeded its request budget"
        try:
            yield "delta", {"content": replies[index]}
            yield "done", {"finish": "stop"}
        finally:
            closed.append(index)

    monkeypatch.setattr(client, "_relay_events", events)
    return client, attempts, closed


def _complete(client, request, stream):
    if not stream:
        return client.chat_completion(request), []
    frames = list(client.stream_chat_completion(request))
    return parse_chunks(frames), frames


def _returned_calls(output, stream):
    if not stream:
        return output["choices"][0]["message"].get("tool_calls", [])
    return [
        call for chunk in output for call in chunk["choices"][0]["delta"].get("tool_calls", [])
    ]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize("choice", ["required", {"type": "function", "function": {"name": "Read"}}])
def test_forced_tool_choice_repairs_plain_text_once(monkeypatch, stream, choice):
    client, attempts, closed = _scripted_client(monkeypatch, ["not a tool call", _tool_reply()])
    request = payload(stream=stream, tools=_read_tools(), tool_choice=choice)
    original = copy.deepcopy(request)
    output, frames = _complete(client, request, stream)
    assert _returned_calls(output, stream)[0]["function"]["name"] == "Read"
    assert len(attempts) == 2 and closed == [0, 1]
    assert attempts[0]["_wapi_request_id"] == "req-1"
    assert attempts[1]["_wapi_request_id"] == "req-1:tool-retry-1"
    assert attempts[1]["_wapi_conv_key"] == "conv-1"
    assert attempts[1]["messages"][:len(original["messages"])] == original["messages"]
    assert attempts[1]["messages"][-2] == {"role": "assistant", "content": "not a tool call"}
    assert attempts[1]["messages"][-1]["role"] == "user"
    assert request == original
    if stream:
        assert frames.count("data: [DONE]\n\n") == 1
        assert "not a tool call" not in "".join(frames)


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
def test_named_tool_choice_rejects_other_allowed_tool(monkeypatch, stream):
    tools = _read_tools() + [{"type": "function", "function": {
        "name": "Write", "parameters": {"type": "object"},
    }}]
    client, attempts, _ = _scripted_client(monkeypatch, [_tool_reply("Write"), _tool_reply()])
    request = payload(
        stream=stream, tools=tools,
        tool_choice={"type": "function", "function": {"name": "Read"}},
    )
    output, _ = _complete(client, request, stream)
    assert _returned_calls(output, stream)[0]["function"]["name"] == "Read"
    assert len(attempts) == 2
    assert "Read" in attempts[1]["messages"][-1]["content"]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
def test_incomplete_tool_call_consumes_retry_hint_before_delivery(monkeypatch, stream):
    client, attempts, _ = _scripted_client(monkeypatch, [_tool_reply(arguments={}), _tool_reply()])
    output, _ = _complete(client, payload(stream=stream, tools=_read_tools()), stream)
    args = json.loads(_returned_calls(output, stream)[0]["function"]["arguments"])
    assert args == {"filePath": "offline.txt"}
    assert len(attempts) == 2
    assert "filePath" in attempts[1]["messages"][-1]["content"]
    assert "必填" in attempts[1]["messages"][-1]["content"]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize("failure", ["required", "named", "incomplete", "incomplete-then-text"])
def test_tool_retry_exhaustion_is_explicit_without_success_terminal(monkeypatch, stream, failure):
    replies = ["invalid plain answer", "still not a call"]
    choice = "required"
    code = "tool_choice_unsatisfied"
    if failure == "named":
        choice = {"type": "function", "function": {"name": "Read"}}
    elif failure.startswith("incomplete"):
        replies = [_tool_reply(arguments={}), _tool_reply(arguments={})]
        if failure == "incomplete-then-text":
            replies[-1] = "gave up filling arguments"
        choice = "auto"
        code = "tool_arguments_incomplete"
    client, attempts, closed = _scripted_client(monkeypatch, replies)
    request = payload(stream=stream, tools=_read_tools(), tool_choice=choice)
    frames = []
    with pytest.raises(YuanbaoWebError) as caught:
        if stream:
            for frame in client.stream_chat_completion(request):
                frames.append(frame)
        else:
            client.chat_completion(request)
    assert caught.value.status_code == 502 and caught.value.code == code
    assert len(attempts) == 2 and closed == [0, 1]
    assert not any(
        chunk["choices"][0]["finish_reason"] is not None for chunk in parse_chunks(frames)
    )
    assert "data: [DONE]\n\n" not in frames
    assert not _returned_calls(parse_chunks(frames), True)
    assert not any(c["choices"][0]["delta"].get("content") for c in parse_chunks(frames))


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize("choice,tools", [
    ("required", []),
    ({"type": "function", "function": {"name": "Absent"}}, _read_tools()),
])
def test_impossible_tool_choice_fails_before_relay(monkeypatch, stream, choice, tools):
    client, attempts, _ = _scripted_client(monkeypatch, ["must not send"])
    with pytest.raises(YuanbaoWebError) as caught:
        _complete(client, payload(stream=stream, tools=tools, tool_choice=choice), stream)
    assert caught.value.status_code == 400 and caught.value.code == "invalid_tool_choice"
    assert attempts == []


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize("choice", ["auto", "none"])
def test_optional_tools_allow_plain_answer_without_retry(monkeypatch, stream, choice):
    client, attempts, _ = _scripted_client(monkeypatch, ["a normal answer"])
    output, _ = _complete(client, payload(stream=stream, tools=_read_tools(), tool_choice=choice), stream)
    assert not _returned_calls(output, stream)
    assert len(attempts) == 1


@pytest.mark.parametrize("outer_stream", [False, True], ids=["relay-iterator", "completion-stream"])
def test_abandoned_stream_aborts_its_exact_request(relay, outer_stream):
    client = make_client(relay)
    stream = client.stream_chat_completion(payload()) if outer_stream else client._relay_events(payload())
    if outer_stream:
        next(stream)  # role chunk, no request yet
    next(stream)  # first content
    stream.close()
    assert [body for path, body in relay.received if path == "/stop"] == [{"req_id": "req-1"}]
    client.chat_completion(payload(_wapi_request_id="req-next", stream=False))
    assert len([path for path, _ in relay.received if path == "/stop"]) == 1


def test_generated_request_id_is_reused_for_abort(relay):
    client = make_client(relay)
    stream = client._relay_events(payload(_wapi_request_id=""))
    next(stream)
    stream.close()
    sent_id = next(body["req_id"] for path, body in relay.received if path == "/chat")
    assert sent_id
    assert [body for path, body in relay.received if path == "/stop"] == [{"req_id": sent_id}]


def test_client_close_aborts_active_request_and_cannot_send_again(relay):
    client = make_client(relay)
    stream = client._relay_events(payload())
    next(stream)
    client.close()
    stream.close()
    assert [body for path, body in relay.received if path == "/stop"] == [{"req_id": "req-1"}]
    assert client._relay_port == 0
    with pytest.raises(YuanbaoWebError) as caught:
        client.chat_completion(payload(stream=False))
    assert caught.value.code == "client_closed"


def test_abort_parent_request_targets_active_tool_retry(relay):
    client = make_client(relay)
    request = payload(_wapi_request_id="req-1:tool-retry-1", _wapi_parent_request_id="req-1")
    stream = client._relay_events(request)
    next(stream)
    assert client.abort("req-1")["status"] == "stopped"
    stream.close()
    assert [body for path, body in relay.received if path == "/stop"] == [{"req_id": "req-1:tool-retry-1"}]


def test_abort_parent_routes_to_retry_even_before_response_headers(monkeypatch):
    class Response:
        def __init__(self):
            self.lines = iter([b'data: {"type":"done","finish":"stop"}\n', b'\n'])
            self.closed = False

        def readline(self):
            return next(self.lines, b"")

        def close(self):
            self.closed = True

    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-pending"))
    client._relay_port = 1
    client._relay_token = lambda: TOKEN
    response = Response()
    targets = []

    def urlopen(req, **kwargs):
        # Simulate gateway cancellation while /chat is waiting for its headers.
        monkeypatch.setattr(client, "_relay_port", 0)
        monkeypatch.setattr(yuanbao_web_client.urllib.request, "urlopen", stop_response)
        assert client.abort("req-1")["status"] == "stopped"
        return response

    class StopResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return b'{"ok":true,"status":"stopped"}'

    def stop_response(req, **kwargs):
        targets.append(json.loads(req.data))
        return StopResponse()

    monkeypatch.setattr(yuanbao_web_client.urllib.request, "urlopen", urlopen)
    request = payload(_wapi_request_id="req-1:tool-retry-1", _wapi_parent_request_id="req-1")
    with pytest.raises(YuanbaoWebError) as caught:
        list(client._relay_events(request))
    assert caught.value.code == "request_cancelled"
    assert targets == [{"req_id": "req-1:tool-retry-1"}]
    assert response.closed


def test_abort_accepted_at_done_delimiter_never_returns_success(monkeypatch):
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-cancel-delimiter"))
    client._relay_port = 1
    client._relay_token = lambda: TOKEN

    class Response:
        closed = False

        def __init__(self):
            self.lines = iter([b'data: {"type":"done","finish":"stop"}\n', b'\n'])

        def readline(self):
            line = next(self.lines, b"")
            if line == b"\n":
                assert client.abort("req-1")["status"] == "stopped"
            return line

        def close(self):
            self.closed = True

    class StopResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return b'{"ok":true,"status":"stopped"}'

    response = Response()

    def urlopen(req, **kwargs):
        return StopResponse() if req.full_url.endswith("/stop") else response

    monkeypatch.setattr(yuanbao_web_client.urllib.request, "urlopen", urlopen)
    with pytest.raises(YuanbaoWebError) as caught:
        list(client._relay_events(payload()))
    assert caught.value.code == "request_cancelled"
    assert response.closed


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize("tool_retry", [False, True], ids=["initial", "tool-retry-root"])
@pytest.mark.parametrize("stopped_frame", [False, True], ids=["plain-done", "stopped-done"])
def test_abort_intent_precedes_sse_done_while_stop_reply_is_blocked(
    monkeypatch, stream, tool_retry, stopped_frame,
):
    """The stop POST starts before SSE done, but its response arrives last."""
    import io

    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="offline-stop-ack-race"))
    client._relay_port = 1
    client._relay_token = lambda: TOKEN
    wire_id = "req-1:tool-retry-1" if tool_retry else "req-1"
    terminal_read_entered = threading.Event()
    stop_post_started = threading.Event()
    allow_stop_reply = threading.Event()
    worker_finished = threading.Event()
    trace, targets, frames, outputs, errors, abort_results, abort_errors = [], [], [], [], [], [], []

    class ChatResponse(io.BytesIO):
        def __init__(self, request_id):
            done = {"type": "done", "finish": "stop"}
            if request_id == wire_id and stopped_frame:
                done["stopped"] = True
            events = [{"type": "delta", "content": "not a tool call"}, done]
            super().__init__("".join(
                "data: " + json.dumps(event, separators=(",", ":")) + "\n\n"
                for event in events
            ).encode("utf-8"))
            self.request_id = request_id

        def readline(self):
            line = super().readline()
            if self.request_id == wire_id and line.startswith(b'data: {"type":"done"'):
                terminal_read_entered.set()
                if not stop_post_started.wait(5):
                    raise AssertionError("stop POST did not start before the SSE terminal frame")
                trace.append("sse_done_before_stop_reply")
            return line

    class StopResponse(io.BytesIO):
        def read(self):
            trace.append("stop_post_started")
            stop_post_started.set()
            if not allow_stop_reply.wait(5):
                raise AssertionError("test did not release the stop reply")
            trace.append("stop_reply")
            return super().read()

    def urlopen(req, **kwargs):
        body = json.loads(req.data)
        if req.full_url.endswith("/stop"):
            targets.append(body)
            return StopResponse(b'{"ok":true,"status":"stopped"}')
        assert req.full_url.endswith("/chat")
        return ChatResponse(body["req_id"])

    monkeypatch.setattr(yuanbao_web_client.urllib.request, "urlopen", urlopen)
    request = payload(stream=stream)
    if tool_retry:
        request.update(tools=_read_tools(), tool_choice="required")

    def consume():
        try:
            if stream:
                for frame in client.stream_chat_completion(request):
                    frames.append(frame)
            else:
                outputs.append(client.chat_completion(request))
        except BaseException as exc:  # Capture thread failures in the test thread.
            errors.append(exc)
        finally:
            trace.append("worker_finished")
            worker_finished.set()

    def abort():
        try:
            abort_results.append(client.abort("req-1"))
        except BaseException as exc:
            abort_errors.append(exc)

    worker = threading.Thread(target=consume, daemon=True)
    stopper = threading.Thread(target=abort, daemon=True)
    worker.start()
    try:
        assert terminal_read_entered.wait(5), "worker never reached its pending terminal read"
        stopper.start()
        assert stop_post_started.wait(5), "abort did not issue its stop POST"
        assert worker_finished.wait(3), "worker waited on the stop reply instead of local intent"
        assert "stop_reply" not in trace, "the intended late-ack interleaving was not exercised"
    finally:
        allow_stop_reply.set()
        worker.join(6)
        if stopper.ident is not None:
            stopper.join(6)

    assert not worker.is_alive() and not stopper.is_alive()
    assert not abort_errors
    assert abort_results == [{"ok": True, "status": "stopped", "request_id": wire_id}]
    assert targets == [{"req_id": wire_id}]
    assert trace.index("stop_post_started") < trace.index("sse_done_before_stop_reply")
    assert trace.index("worker_finished") < trace.index("stop_reply")
    assert len(errors) == 1 and isinstance(errors[0], YuanbaoWebError), (trace, outputs, frames, errors)
    assert errors[0].code == "request_cancelled" and errors[0].status_code == 499
    assert outputs == []
    assert "data: [DONE]\n\n" not in frames
    assert not any(
        choice.get("finish_reason") is not None
        for chunk in parse_chunks(frames) for choice in chunk.get("choices", [])
    )
    assert client._active_requests == {} and client._abort_results == {}
    # A late stop reply cannot cancel or leave a stop cache on a later request.
    assert client.chat_completion(payload(_wapi_request_id="req-next"))["choices"][0]["finish_reason"] == "stop"
    assert targets == [{"req_id": wire_id}]


@pytest.mark.parametrize("stream", [False, True], ids=["nonstream", "stream"])
@pytest.mark.parametrize("stopped", [None, False, True], ids=["normal-done", "explicit-not-stopped", "stopped"])
def test_relay_stopped_terminal_is_not_a_success_without_local_abort(relay, stream, stopped):
    done = {"finish": "stop"}
    if stopped is not None:
        done["stopped"] = stopped
    relay.events = [("delta", {"content": "partial answer"}), ("done", done)]
    client = make_client(relay)
    frames = []
    if stopped is True:
        with pytest.raises(YuanbaoWebError) as caught:
            if stream:
                for frame in client.stream_chat_completion(payload()):
                    frames.append(frame)
            else:
                client.chat_completion(payload(stream=False))
        assert caught.value.code == "request_cancelled" and caught.value.status_code == 499
        assert "data: [DONE]\n\n" not in frames
        assert not any(
            choice.get("finish_reason") is not None
            for chunk in parse_chunks(frames) for choice in chunk.get("choices", [])
        )
    else:
        output, frames = _complete(client, payload(stream=stream), stream)
        if stream:
            assert parse_chunks(frames)[-1]["choices"][0]["finish_reason"] == "stop"
            assert frames.count("data: [DONE]\n\n") == 1
        else:
            assert output["choices"][0]["finish_reason"] == "stop"
    assert not [path for path, _ in relay.received if path == "/stop"]
    assert client._active_requests == {} and client._abort_results == {}


def test_tool_repair_preserves_generated_conversation_key(monkeypatch):
    client, attempts, _ = _scripted_client(monkeypatch, ["plain answer", _tool_reply()])
    request = payload(tools=_read_tools(), tool_choice="required")
    request.pop("_wapi_conv_key", None)
    original = copy.deepcopy(request)
    client.chat_completion(request)
    requests = [client._relay_body(attempt) for attempt in attempts]
    assert len(requests) == 2
    assert requests[0]["conv_key"] == requests[1]["conv_key"]
    assert request == original


def test_relay_meta_request_mismatch_fails_closed(relay):
    relay.events = [("meta", {"req_id": "another-request"}), ("done", {"finish": "stop"})]
    client = make_client(relay)
    with pytest.raises(YuanbaoWebError) as caught:
        list(client._relay_events(payload()))
    assert caught.value.code == "request_id_mismatch"
    assert [body for path, body in relay.received if path == "/stop"] == [{"req_id": "req-1"}]


def test_full_history_and_tool_results_are_replayed_without_mutation(relay):
    client = make_client(relay)
    messages = [
        {"role": "system", "content": "offline system"},
        {"role": "user", "content": "first user turn"},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call-offline", "type": "function", "function": {
                "name": "Read", "arguments": '{"filePath":"offline.txt"}',
            },
        }]},
        {"role": "tool", "tool_call_id": "call-offline", "content": "offline tool result"},
        {"role": "assistant", "content": "first assistant answer"},
        {"role": "user", "content": "second user turn"},
    ]
    original = copy.deepcopy(messages)
    body = client._relay_body(payload(messages=messages, tools=_read_tools()))
    prompt = body["prompt"]
    for text in ("offline system", "first user turn", "offline tool result",
                 "first assistant answer", "second user turn", "offline.txt"):
        assert text in prompt
    assert '<tool_result tool="Read">' in prompt
    assert prompt.index("first user turn") < prompt.index("second user turn")
    assert messages == original


# ── driver / bridge / profile gates ─────────────────────────────

def _runtime():
    rt = SessionRuntime("acc-yb", kind="yuanbao", token=TOKEN, single_active=True)
    rt.to(ProcessState.SPAWNING)
    rt.mark_ready()
    return rt


def test_driver_prepare_requires_profile_and_reports_login():
    driver = YuanbaoDriver()
    rt = _runtime()
    with pytest.raises(DriverUnavailable):
        driver.prepare(rt, account={"id": "acc-yb", "provider": "yuanbao"})
    with pytest.raises(DriverUnavailable):
        driver.prepare(rt, account=None)


def test_delete_remains_explicitly_unsupported_without_verified_site_contract():
    with pytest.raises(NotSupported) as caught:
        YuanbaoDriver().delete_chat(_runtime(), "offline-chat")
    assert caught.value.status == 501
    assert caught.value.code == "delete_unsupported"


def test_bridge_relay_push_forwards_five_kinds_only():
    from webai2api.yuanbao_browser import YuanbaoBrowserBridge

    rt = _runtime()
    q = rt.register_queue("req-1")
    bridge = YuanbaoBrowserBridge(rt)
    assert bridge.relay_push("req-1", "delta", json.dumps({"content": "hi"})) is True
    assert q.get(timeout=1) == ("delta", json.dumps({"content": "hi"}))
    assert bridge.relay_push("req-1", "sixth", "{}") is False
    assert bridge.relay_push("req-1", "done", json.dumps({"finish": "stop"})) is True
    assert q.get(timeout=1)[0] == "done"


def test_page_js_contains_bridge_entrypoints_and_no_secret_export():
    from webai2api.yuanbao_browser import _relay_js

    js = _relay_js()
    for token in ("__ybRelayStart", "__ybRelayStop", "__ybCheckLogin",
                  "/api/user/agent/conversation/create", "/api/chat/"):
        assert token in js
    assert "hy_token" not in js and "hy_user" not in js


def _catalog_fixture():
    return {"data": {"modelList": [{
        "chatModelId": "offline-family", "modelName": "Offline Hy4", "token": "must-not-export",
        "agentModeModelList": [
            {"modelId": "offline-quick", "modelName": "快速回答", "modeType": 1,
             "supportFunctions": [], "disable": False, "chooseDefault": True},
            {"modelId": "offline-deep", "modelName": "深度思考", "modeType": 2},
            {"modelId": "offline-expert", "modelName": "专家模式", "modeType": 3,
             "modeId": "hy4_expert", "modelDesc": "offline expert description", "isAgentModeModel": True},
        ],
        "subModelList": [{"chatModelId": "offline-child", "modelName": "Offline child"}],
    }]}, "account_id": "must-not-export", "cookie": "must-not-export"}


def test_catalog_sanitizer_only_exposes_public_model_fields():
    from webai2api.yuanbao_browser import sanitize_model_catalog

    catalog = sanitize_model_catalog(_catalog_fixture())
    assert catalog == {"models": [{
        "id": "offline-family", "name": "Offline Hy4", "modes": [
            {"chat_model_id": "offline-quick", "name": "快速回答", "mode_type": 1,
             "support_functions": [], "disable": False, "choose_default": True},
            {"chat_model_id": "offline-deep", "name": "深度思考", "mode_type": 2},
            {"chat_model_id": "offline-expert", "name": "专家模式", "mode_type": 3,
             "mode_id": "hy4_expert", "description": "offline expert description", "is_agent_mode_model": True},
        ],
        "sub_models": [{"id": "offline-child", "name": "Offline child", "modes": []}],
    }]}
    assert "must-not-export" not in json.dumps(catalog)
    assert sanitize_model_catalog(catalog) == catalog


def test_model_catalog_bridge_uses_scoped_queue_and_discards_it_after_read():
    from webai2api.yuanbao_browser import YuanbaoBrowserBridge

    rt = _runtime()
    bridge = YuanbaoBrowserBridge(rt)
    bridge.page_loaded = True
    calls = []

    def evaluate(expr):
        calls.append(expr)
        assert len(rt.queues) == 1
        request_id = next(iter(rt.queues))
        assert request_id.startswith("models-")
        rt.push(request_id, "meta", json.dumps(_catalog_fixture()))
        return True

    bridge.eval_js = evaluate
    assert bridge.model_catalog()["models"][0]["id"] == "offline-family"
    assert len(calls) == 1 and "__ybRelayModels" in calls[0]
    assert rt.queues == {}


def test_model_catalog_bridge_fails_closed_without_page_or_valid_response():
    from webai2api.yuanbao_browser import YuanbaoBrowserBridge, YuanbaoBrowserError

    rt = _runtime()
    bridge = YuanbaoBrowserBridge(rt)
    with pytest.raises(YuanbaoBrowserError):
        bridge.model_catalog()
    bridge.page_loaded = True

    def evaluate(expr):
        rt.push(next(iter(rt.queues)), "error", '{"status":401,"token":"must-not-export"}')
        return True

    bridge.eval_js = evaluate
    with pytest.raises(YuanbaoBrowserError) as caught:
        bridge.model_catalog()
    assert "must-not-export" not in str(caught.value)
    assert rt.queues == {}


@pytest.fixture
def host_relay():
    from webai2api.browser_session.server import RelayServer, _Handler

    rt = _runtime()
    rt.logged_in = True
    driver = YuanbaoDriver()
    driver._bridge = SimpleNamespace(page_loaded=True, model_catalog=lambda: _catalog_fixture())
    srv = RelayServer(("127.0.0.1", 0), _Handler)
    srv.runtime, srv.driver, srv.relay_token = rt, driver, TOKEN
    srv.single_active, srv.conv_hold_s = True, 0.0
    worker = threading.Thread(target=srv.serve_forever, daemon=True)
    worker.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def test_model_catalog_route_requires_token_and_returns_only_whitelist(host_relay):
    import urllib.request

    url = f"http://127.0.0.1:{host_relay.server_address[1]}/models"
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(url, timeout=3)
    assert caught.value.code == 401
    caught.value.close()
    req = urllib.request.Request(url, headers={"X-Relay-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=3) as response:
        catalog = json.loads(response.read())
    assert catalog["models"][0]["modes"][0]["chat_model_id"] == "offline-quick"
    assert "must-not-export" not in json.dumps(catalog)
    assert host_relay.runtime.queues == {}


def test_model_catalog_route_reports_page_not_ready_without_raw_errors(host_relay):
    import urllib.request

    host_relay.driver._bridge.page_loaded = False
    url = f"http://127.0.0.1:{host_relay.server_address[1]}/models"
    req = urllib.request.Request(url, headers={"X-Relay-Token": TOKEN})
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(req, timeout=3)
    assert caught.value.code == 503
    assert json.loads(caught.value.read())["code"] == "page_not_ready"
    caught.value.close()


def test_stream_meta_forwards_only_request_and_chat_id(host_relay):
    import urllib.request

    def start(req_id, request):
        host_relay.runtime.push(req_id, "meta", json.dumps({
            "chat_id": "offline-created-chat", "url": "must-not-export", "token": "must-not-export",
        }))
        host_relay.runtime.push(req_id, "done", '{"finish":"stop"}')

    host_relay.driver._bridge.start_chat = start
    url = f"http://127.0.0.1:{host_relay.server_address[1]}/chat"
    req = urllib.request.Request(url, method="POST", data=json.dumps({
        "req_id": "offline-meta", "conv_key": "offline-conv", "prompt": "offline prompt",
    }).encode(), headers={"X-Relay-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as response:
        events = [json.loads(line[6:]) for line in response.read().decode().splitlines() if line.startswith("data: ")]
    assert {"type": "meta", "req_id": "offline-meta", "chat_id": "offline-created-chat"} in events
    assert "must-not-export" not in json.dumps(events)


def test_bridge_start_chat_rejects_before_page_loaded():
    from webai2api.yuanbao_browser import YuanbaoBrowserBridge

    bridge = YuanbaoBrowserBridge(_runtime())
    with pytest.raises(Exception):
        bridge.start_chat("req-1", {"prompt": "hi"})


_RELAY_ABORT_HARNESS = r"""
var relaySource = __RELAY_JS__;
global.window = global;
global.location = { pathname: '/chat/naQivTmsDa' };
global.__ybReq = { m: {} };

var pushed = [];
var calls = [];
var createEntered = null;
var createWaiter = new Promise(function(resolve){ createEntered = resolve; });
var createSignal = null;

global.pywebview = {
  api: {
    relay_push: async function(reqId, kind, data) {
      pushed.push({ reqId: reqId, kind: kind, data: JSON.parse(data) });
      return true;
    }
  }
};

function abortError() {
  var e = new Error('The operation was aborted.');
  e.name = 'AbortError';
  return e;
}
global.fetch = function(url, opts) {
  calls.push(String(url));
  if (String(url).indexOf('/api/user/agent/conversation/create') >= 0) {
    createSignal = opts && opts.signal;
    createEntered();
    return new Promise(function(resolve, reject) {
      if (!createSignal) { reject(new Error('createConversation called without signal')); return; }
      if (createSignal.aborted) { reject(abortError()); return; }
      createSignal.addEventListener('abort', function(){ reject(abortError()); }, { once: true });
    });
  }
  return Promise.reject(new Error('unexpected fetch during abort: ' + String(url)));
};

function assert(cond, msg) {
  if (!cond) throw new Error('ASSERT: ' + msg);
}
function withTimeout(p, ms, label) {
  return Promise.race([p, new Promise(function(_, reject) {
    setTimeout(function(){ reject(new Error('timeout waiting for ' + label)); }, ms);
  })]);
}

eval(relaySource);

(async function(){
  try {
    var reqId = 'req-abort-create';
    var start = window.__ybRelayStart(reqId, { prompt: 'hi' });
    await withTimeout(createWaiter, 2000, 'createConversation fetch');
    assert(createSignal !== null, 'createConversation fetch received a signal');
    assert(window.__ybRelayStop(reqId) === true, 'stop found the active slot');
    assert(createSignal.aborted === true, 'abort propagated to createConversation signal');
    await withTimeout(start, 2000, 'start settling after abort');
    assert(window.__ybRelayStop(reqId) === false, 'active slot released promptly');
    assert(calls.length === 1, 'only createConversation was fetched, got: ' + calls.join(', '));
    assert(pushed.length === 1, 'only one terminal event pushed, got: ' + JSON.stringify(pushed));
    assert(pushed[0].kind === 'done', 'done event pushed');
    assert(pushed[0].data.finish === 'stop' && pushed[0].data.stopped === true,
           'done event marks stopped, got: ' + JSON.stringify(pushed[0].data));
    assert(!pushed.some(function(ev){ return ev.kind === 'delta' || ev.kind === 'reasoning'; }),
           'no success content emitted');
    console.log('PASS');
  } catch (e) {
    console.error('FAIL: ' + ((e && e.stack) || e));
    process.exitCode = 1;
  }
})();
"""


def test_abort_during_create_conversation_releases_active_slot():
    """Abort while createConversation is in flight must not leave the slot busy."""
    import shutil
    import subprocess
    import sys

    from webai2api.yuanbao_browser import _relay_js

    node = shutil.which("node")
    if not node:
        pytest.skip("node runtime unavailable for offline relay JS harness")
    script = _RELAY_ABORT_HARNESS.replace("__RELAY_JS__", json.dumps(_relay_js(), ensure_ascii=False))
    completed = subprocess.run(
        [node, "-"], input=script.encode("utf-8"), capture_output=True, timeout=20,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    assert completed.returncode == 0, (
        completed.stderr.decode("utf-8", "replace") or completed.stdout.decode("utf-8", "replace")
    )
    assert "PASS" in completed.stdout.decode("utf-8", "replace")


@pytest.mark.parametrize("sdk", ["business", "request", "missing"])
def test_model_catalog_page_sdk_is_offline_and_sanitized(sdk):
    import shutil
    import subprocess

    from webai2api.yuanbao_browser import _relay_js, sanitize_model_catalog

    node = shutil.which("node")
    if not node:
        pytest.skip("node runtime unavailable for offline catalog JS harness")
    setup = r"""
const pushed = [], calls = [];
global.window = global;
global.location = {pathname:'/chat/naQivTmsDa'};
global.fetch = function(){ throw new Error('network forbidden in catalog unit test'); };
global.pywebview = {api:{relay_push:async function(id,kind,data){pushed.push({id,kind,data:JSON.parse(data)});return true;}}};
global.__ybReq = function(id){
  if (mode === 'business' && id === 209505) return {C:{getModelList:async function(){calls.push(['business']);return fixture.data.modelList;}}};
  if (mode === 'request' && id === 237970) return {request:async function(req){calls.push(['request',req]);return fixture;}};
  throw new Error('offline SDK missing');
};
"""
    script = (
        "const mode=" + json.dumps(sdk) + ";const fixture=" + json.dumps(_catalog_fixture(), ensure_ascii=False) + ";\n"
        + setup + "\n" + _relay_js()
        + "\nwindow.__ybRelayModels('offline-models').then(function(){process.stdout.write(JSON.stringify({pushed,calls}));});\n"
    )
    completed = subprocess.run([node, "-"], input=script.encode("utf-8"), capture_output=True, timeout=10)
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    result = json.loads(completed.stdout)
    assert len(result["pushed"]) == 1
    event = result["pushed"][0]
    assert event["id"] == "offline-models"
    assert "must-not-export" not in completed.stdout.decode("utf-8")
    if sdk == "missing":
        assert event["kind"] == "error"
        assert event["data"]["code"] == "model_catalog_unavailable"
        assert result["calls"] == []
    else:
        assert event["kind"] == "meta"
        assert event["data"] == sanitize_model_catalog(_catalog_fixture())
        if sdk == "business":
            assert result["calls"] == [["business"]]
        else:
            assert result["calls"] == [["request", {
                "apiType": "GET_MODEL_LIST", "data": {"agentId": "naQivTmsDa"}, "hideTip": True,
            }]]


@pytest.mark.parametrize("parent,leaf", [
    ("offline-hy-family", "offline-expert"),
    ("offline-hy-family", "offline-hy-family"),
    ("offline-hy-family", "offline-hy-thinking"),
    ("offline-ds-family", "offline-ds-family"),
    ("offline-ds-family", "offline-ds-thinking"),
    (None, "offline-legacy-leaf"),
    ("", "offline-legacy-leaf"),
], ids=["expert", "hy-quick", "hy-thinking", "ds-quick", "ds-thinking", "no-parent", "empty-parent"])
def test_page_chat_serializes_parent_and_selected_leaf_without_ui_mode_fields(parent, leaf):
    import shutil
    import subprocess

    from webai2api.yuanbao_browser import _relay_js

    node = shutil.which("node")
    if not node:
        pytest.skip("node runtime unavailable for offline chat body harness")
    model = {
        "chat_model_id": leaf, "model_literal": "offline-model-literal", "support_functions": [],
    }
    if parent is not None:
        model["parent_model_id"] = parent
    request = {"model": model, "prompt": "offline prompt", "search": False}
    setup = r"""
const pushed = [], calls = [];
global.window = global;
global.location = {pathname:'/chat/offline-agent'};
global.$webApi = {setContextualRequestHeaders:async function(){}};
global.pywebview = {api:{relay_push:async function(id,kind,data){pushed.push({id,kind,data:JSON.parse(data)});return true;}}};
global.fetch = async function(url, opts){
  calls.push({url,method:opts.method,body:JSON.parse(opts.body)});
  if (url === '/api/user/agent/conversation/create') {
    return {ok:true,text:async function(){return JSON.stringify({id:'offline-created-chat'});}};
  }
  if (url === '/api/chat/offline-created-chat') {
    return {ok:true,headers:{get:function(){return 'application/json';}},
            text:async function(){return JSON.stringify({type:'text',text:'OK',stopReason:'stop'});}};
  }
  throw new Error('unmocked network forbidden: ' + url);
};
"""
    script = (
        "const request=" + json.dumps(request) + ";\n" + setup + "\n" + _relay_js()
        + "\nwindow.__ybRelayStart('offline-chat-request',request).then(function(){process.stdout.write(JSON.stringify({pushed,calls}));});\n"
    )
    completed = subprocess.run([node, "-"], input=script.encode("utf-8"), capture_output=True, timeout=10)
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    result = json.loads(completed.stdout)
    assert [(call["url"], call["method"]) for call in result["calls"]] == [
        ("/api/user/agent/conversation/create", "POST"), ("/api/chat/offline-created-chat", "POST"),
    ]
    body = result["calls"][1]["body"]
    assert body["chatModelId"] == leaf
    assert isinstance(body["chatModelExtInfo"], str)
    assert json.loads(body["chatModelExtInfo"]) == {
        "modelId": parent or leaf, "agentModeModelSetting": {"modelId": leaf},
    }
    assert body["options"] == {}
    assert body["supportFunctions"] == []
    for field in ("modeType", "modeId", "isAgentModeModel", "expert", "parent_model_id"):
        assert field not in body
        assert field not in json.loads(body["chatModelExtInfo"])
    assert [event["kind"] for event in result["pushed"]] == ["meta", "delta", "done"]
    assert result["pushed"][-1]["data"] == {"finish": "stop"}
