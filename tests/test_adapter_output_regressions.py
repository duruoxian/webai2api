"""Offline adapter fidelity/port regressions; synthetic responses and no upstream."""
from __future__ import annotations

import io
import json
import logging
import socket
import http.client
import ssl

import pytest

from webai2api import egress, models_config
from webai2api.adapters import netutil
from webai2api.adapters.openai_compat import client as compat
from webai2api.adapters.openai_compat.config import OpenAICompatConfig
from webai2api.tools.profile import default_profile


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    monkeypatch.setattr(models_config, "internal_id", lambda model: model)
    monkeypatch.setattr(compat, "get_profile", default_profile)

    def forbidden(*args, **kwargs):
        raise AssertionError("adapter regression attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def client(monkeypatch, response, *, proto="auto"):
    c = compat.OpenAICompatClient(
        OpenAICompatConfig("offline", "https://unused.invalid/v1", "", tool_proto=proto),
        logging.getLogger("test.adapter.offline"),
    )
    monkeypatch.setattr(c, "_open", lambda *args, **kwargs: response)
    return c


def payload():
    return {"model": "offline-model", "messages": [{"role": "user", "content": "hello"}]}


def sse(*events):
    return io.BytesIO("".join(
        "data: " + (ev if isinstance(ev, str) else json.dumps(ev)) + "\n\n"
        for ev in events
    ).encode())


def objects(frames):
    return [json.loads(f[6:]) for f in frames if f.startswith("data: {")]


@pytest.mark.parametrize("prefix", [False, True])
def test_compat_inband_error_is_not_success(monkeypatch, prefix):
    events = [{"error": {"message": "offline upstream failure", "type": "server_error"}}]
    if prefix:
        events.insert(0, {"choices": [{"delta": {"content": "partial"}}]})
    response = sse(*events)
    c = client(monkeypatch, response)
    emitted = []
    with pytest.raises(compat.OpenAICompatError, match="offline upstream failure"):
        for frame in c.stream_chat_completion(payload()):
            emitted.append(frame)
    assert "data: [DONE]\n\n" not in emitted
    assert all(o["choices"][0]["finish_reason"] is None for o in objects(emitted))
    assert response.closed


@pytest.mark.parametrize("body", [
    b"", b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
    b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
])
def test_compat_unfinished_eof_cannot_claim_stop(monkeypatch, body):
    response = io.BytesIO(body)
    c = client(monkeypatch, response)
    emitted = []
    with pytest.raises(compat.OpenAICompatError) as caught:
        for frame in c.stream_chat_completion(payload()):
            emitted.append(frame)
    assert caught.value.kind == "upstream_incomplete"
    assert "data: [DONE]\n\n" not in emitted
    assert response.closed


@pytest.mark.parametrize("reason", ["stop", "length", "content_filter"])
def test_compat_stream_preserves_finish_and_reasoning(monkeypatch, reason):
    response = sse(
        {"choices": [{"delta": {"reasoning_content": "thought"}}]},
        {"choices": [{"delta": {"content": "answer"}, "finish_reason": reason}]},
        {"choices": [], "usage": {"total_tokens": 7}}, "[DONE]",
    )
    frames = list(client(monkeypatch, response).stream_chat_completion(payload()))
    chunks = objects(frames)
    assert chunks[-1]["choices"][0]["finish_reason"] == reason
    assert any(c["choices"][0]["delta"].get("reasoning_content") == "thought" for c in chunks)
    assert chunks[-1]["usage"] == {"total_tokens": 7}
    assert frames.count("data: [DONE]\n\n") == 1
    assert response.closed


def test_compat_multiline_sse_preserves_reasoning(monkeypatch):
    response = io.BytesIO(
        b'data: {"choices":\r\ndata: [{"delta":{"reasoning_content":"thought"},"finish_reason":"stop"}]}\r\n\r\n'
    )
    chunks = objects(list(client(monkeypatch, response).stream_chat_completion(payload())))
    assert any(c["choices"][0]["delta"].get("reasoning_content") == "thought" for c in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert response.closed


@pytest.mark.parametrize("proto", ["auto", "pseudo", "native"])
@pytest.mark.parametrize("content", [None, "", "answer"])
def test_compat_nonstream_preserves_reasoning_and_length(monkeypatch, proto, content):
    response = io.BytesIO(json.dumps({"choices": [{
        "message": {"content": content, "reasoning_content": "thought"},
        "finish_reason": "length",
    }]}).encode())
    out = client(monkeypatch, response, proto=proto).chat_completion(payload())["choices"][0]
    assert out["message"]["reasoning_content"] == "thought"
    assert out["message"]["content"] == content
    assert out["finish_reason"] == "length"
    assert response.closed


def test_compat_consumer_close_releases_response(monkeypatch):
    response = sse({"choices": [{"delta": {"content": "partial"}}]})
    stream = client(monkeypatch, response).stream_chat_completion(payload())
    next(stream)
    next(stream)
    stream.close()
    assert response.closed


@pytest.mark.parametrize("mode", ["custom", "system"])
@pytest.mark.parametrize("url,port", [
    ("https://target.invalid:8443/path", 8443),
    ("http://target.invalid:8081/path", 8081),
    ("https://target.invalid/path", 443),
    ("http://target.invalid/path", 80),
])
def test_proxy_tunnel_uses_actual_target_port(monkeypatch, mode, url, port):
    monkeypatch.setattr(egress, "system_proxy_for", lambda host: "http://proxy.invalid:8080")
    conn = netutil.open_conn(url, 30, egress=mode, proxy="http://proxy.invalid:8080")
    try:
        assert conn._tunnel_host == "target.invalid"
        assert conn._tunnel_port == port
        assert conn.host == "proxy.invalid"
    finally:
        conn.close()


@pytest.mark.parametrize("https,port", [(True, 8443), (True, 443), (False, 443), (False, 8081)])
def test_https_proxy_target_tls_follows_connection_scheme(monkeypatch, https, port):
    from webai2api.proxy import Proxy

    wrapped = []

    class Socket:
        def settimeout(self, timeout):
            pass

        def sendall(self, raw):
            assert f"CONNECT target.invalid:{port}".encode() in raw

        def recv(self, size):
            return b"HTTP/1.1 200 Connection established\r\n\r\n"

    sock = Socket()

    class Context:
        def wrap_socket(self, source, *, server_hostname):
            wrapped.append(server_hostname)
            return source

    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: sock)
    monkeypatch.setattr(ssl, "create_default_context", Context)
    cls = http.client.HTTPSConnection if https else http.client.HTTPConnection
    conn = cls("target.invalid", port, timeout=30)
    Proxy("https", "proxy.invalid", 8080).apply(conn, "target.invalid", port)
    assert wrapped == ["proxy.invalid"] + (["target.invalid"] if https else [])
