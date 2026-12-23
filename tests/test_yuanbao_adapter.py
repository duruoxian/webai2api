"""Offline contracts only: injected hosts/specs, synthetic SSE, no website I/O."""
from __future__ import annotations

import io
import json
import socket
import threading
from dataclasses import FrozenInstanceError, replace
from itertools import count
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from webai2api import models_config
from webai2api.adapters.yuanbao import (
    AbortResult,
    MAX_INFLIGHT_PER_ACCOUNT,
    ModelUnmapped,
    SessionBusyError,
    YuanbaoClient,
    YuanbaoConfig,
    YuanbaoError,
    map_yuanbao_event,
)
from webai2api.adapters.yuanbao import client as client_module
from webai2api.adapters.yuanbao.config import build_config
from webai2api.adapters.yuanbao.pool import build_pool
from webai2api.transport import Event

_P2_INTERNAL_SPEC = getattr(models_config, "internal_spec", None)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("offline Yuanbao contracts must not connect or register a provider")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(models_config, "register_provider", forbidden)
    monkeypatch.setattr(models_config, "internal_id", forbidden)
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "unused-models.json")
    # P2 is a separate workstream. Supply its documented shape, never a catalog edit.
    monkeypatch.setattr(models_config, "internal_spec", lambda model: spec(), raising=False)


def spec(**overrides):
    return SimpleNamespace(**{
        "id": "", "chat_model_id": "offline-chat-id",
        "model_literal": "offline-site-literal", "support_functions": (),
        **overrides,
    })


class FakeReader:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.chunks)

    def close(self):
        self.closed = True


class FakeHost:
    def __init__(self, chunks=()):
        self.chunks = chunks
        self.sent = []
        self.readers = []
        self.stop_calls = []
        self.send_error = None
        self.stop_error = None
        self.stop_result = {"ok": True, "mechanism": "site_cancel"}

    def send(self, body):
        self.sent.append(body)
        if self.send_error is not None:
            raise self.send_error
        reader = FakeReader(self.chunks)
        self.readers.append(reader)
        return reader

    def abort(self, request_id, *, timeout_s):
        self.stop_calls.append((request_id, timeout_s))
        if self.stop_error is not None:
            raise self.stop_error
        return self.stop_result


_ACCOUNTS = count()


def make_client(host=None, *, account=None, enabled=True):
    account = account if account is not None else f"offline-account-{next(_ACCOUNTS)}"
    return YuanbaoClient(
        YuanbaoConfig(account_id=account, enabled=enabled),
        host=host if host is not None else FakeHost(),
    )


def request(request_id="req-1", *, conv="conv-1", **overrides):
    return {
        "model": "yb-placeholder", "prompt": "offline prompt",
        "_wapi_request_id": request_id, "_wapi_conv_key": conv, **overrides,
    }


def send(client, req=None):
    req = request() if req is None else req
    return client.send(client.ensure_session(req["_wapi_conv_key"]), req)


def test_think_text_done_become_transport_events_and_reader_closes():
    host = FakeHost([
        {"type": "think", "content": "思考"}, {"type": "text", "msg": "2"},
        {"type": "done"}, {"type": "text", "msg": "must not leak after done"},
    ])
    client = make_client(host)
    assert list(send(client)) == [
        Event("reasoning", delta="思考"), Event("text", delta="2"),
        Event("finish", reason="stop"),
    ]
    assert host.readers[0].closed
    assert not client.lease_busy()


def test_shared_host_vocabulary_and_unknown_types_are_ignored():
    client = make_client(FakeHost([
        {"type": "meta", "req_id": "req-1"}, {"type": "future", "msg": "DROP"},
        "data: not-json\n\ndata: [1,2]\n\n", None,
        {"type": "reasoning", "content": "r"}, {"type": "delta", "content": "t"},
        {"type": "done"},
    ]))
    assert list(send(client)) == [
        Event("reasoning", delta="r"), Event("text", delta="t"), Event("finish", reason="stop"),
    ]
    assert map_yuanbao_event({"type": "unknown", "delta": "DROP"}) is None
    assert map_yuanbao_event(None) is None
    assert map_yuanbao_event({"type": "text", "msg": {"private": "not text"}}) is None


def test_fake_sse_handles_split_utf8_crlf_comments_and_multiline_data():
    wire = (
        ': heartbeat\r\nevent: message\r\ndata: {"type":"think",\r\n'
        'data: "content":"思考"}\r\n\r\ndata: {"type":"text","msg":"2"}\r\n\r\n'
        'data: [DONE]\r\n\r\n'
    ).encode("utf-8")
    # One byte per chunk forces splits inside Chinese UTF-8 sequences and SSE fields.
    client = make_client(FakeHost([wire[i:i + 1] for i in range(len(wire))]))
    assert list(send(client)) == [
        Event("reasoning", delta="思考"), Event("text", delta="2"), Event("finish", reason="stop"),
    ]


@pytest.mark.parametrize("marker", [
    {"type": "done"}, {"done": True}, {"stopReason": "normal"},
    {"stopReason": "error"}, {"stopReason": ""}, {"stopReason": None},
])
def test_each_terminal_marker_finishes_once_without_using_stop_reason_value(marker):
    client = make_client(FakeHost([
        {"type": "text", "msg": "2"}, marker, {"type": "text", "msg": "DROP"},
    ]))
    assert list(send(client)) == [Event("text", delta="2"), Event("finish", reason="stop")]


def test_terminal_text_is_preserved_and_lock_released_before_finish_is_consumed():
    client = make_client(FakeHost([{"type": "text", "msg": "last", "stopReason": "done"}]))
    stream = send(client)
    assert next(stream) == Event("text", delta="last")
    assert next(stream) == Event("finish", reason="stop")
    assert not client.lease_busy()  # No next()/close() after finish is needed to release.
    stream.close()


@pytest.mark.parametrize("chunks, expected", [
    ([], []),
    ([{"type": "text", "msg": "tail"}], [Event("text", delta="tail")]),
    ([b'data: {"type":"text","msg":"tail"}'], [Event("text", delta="tail")]),
])
def test_reader_close_without_terminal_is_finish_length_not_verified_success(chunks, expected):
    client = make_client(FakeHost(chunks))
    assert list(send(client)) == [*expected, Event("finish", reason="length")]


def test_model_body_uses_internal_spec_pair_and_no_external_name_passthrough(monkeypatch):
    calls = []

    def resolve(model):
        calls.append(model)
        return spec(support_functions=("offline-search",))

    monkeypatch.setattr(models_config, "internal_spec", resolve)
    host = FakeHost([{"type": "done"}])
    client = make_client(host)
    list(send(client, request(model="YB-PLACEHOLDER")))
    assert calls == ["YB-PLACEHOLDER"]  # Case resolution belongs to models_config, not a second map.
    assert host.sent == [{
        "req_id": "req-1", "conv_key": "conv-1", "prompt": "offline prompt",
        "model": "offline-site-literal", "chatModelId": "offline-chat-id",
        "supportFunctions": ["offline-search"],
    }]
    assert host.sent[0]["model"] != "YB-PLACEHOLDER"  # Test assertion, never runtime assert.
    assert client.ensure_session("conv-1").resume is False


@pytest.mark.parametrize("effort,expected", [(None, "offline-quick"), ("low", "offline-quick"), ("high", "offline-deep")])
def test_event_bridge_selects_the_same_configured_modes(monkeypatch, effort, expected):
    monkeypatch.setattr(models_config, "internal_spec", lambda _: spec(
        chat_model_id="", mode_type=None, modes={
            "low": {"chat_model_id": "offline-quick", "support_functions": [], "mode_type": 1},
            "high": {"chat_model_id": "offline-deep", "support_functions": ["offline-think"], "mode_type": 2},
        },
    ))
    host = FakeHost([{"type": "done"}])
    client = make_client(host)
    list(send(client, request(reasoning_effort=effort)))
    assert host.sent[0]["chatModelId"] == expected
    assert host.sent[0]["supportFunctions"] == (["offline-think"] if effort == "high" else [])
    assert "modeType" not in host.sent[0]


@pytest.mark.parametrize("effort", ["medium", "low"])
def test_event_bridge_rejects_expert_lower_gears(monkeypatch, effort):
    monkeypatch.setattr(models_config, "internal_spec", lambda _: spec(
        chat_model_id="offline-expert", mode_type=3, modes={},
    ))
    host = FakeHost([{"type": "done"}])
    client = make_client(host)
    with pytest.raises(YuanbaoError) as caught:
        list(send(client, request(reasoning_effort=effort)))
    assert caught.value.status_code == 400
    assert caught.value.code == "unsupported_reasoning_effort"
    assert host.sent == []


def test_actual_p2_internal_spec_bridge_without_reading_or_writing_catalog(monkeypatch):
    if _P2_INTERNAL_SPEC is None:
        pytest.skip("P2 internal_spec not installed; separate missing-accessor contract still applies")
    registry = {"models": {"yb-placeholder": {"provider": "yuanbao", "internal": {
        "id": "", "chat_model_id": "p2-offline-id", "model_literal": "p2-offline-literal",
        "support_functions": ["offline-search"],
    }}}, "internal_map": {}}
    monkeypatch.setattr(models_config, "internal_spec", _P2_INTERNAL_SPEC)
    monkeypatch.setattr(models_config, "load", lambda: registry)
    host = FakeHost([{"type": "done"}])
    client = make_client(host)
    assert list(send(client, request(model="YB-PLACEHOLDER"))) == [Event("finish", reason="stop")]
    assert host.sent[0]["model"] == "p2-offline-literal"
    assert host.sent[0]["chatModelId"] == "p2-offline-id"
    assert host.sent[0]["supportFunctions"] == ["offline-search"]
    registry["models"] = {}
    registry["internal_map"] = {"yb-placeholder": "legacy-id-without-web-pair"}
    with pytest.raises(ModelUnmapped):
        list(send(client, request("req-2")))
    assert len(host.sent) == 1  # A v1 string is not a valid Yuanbao request pair.


@pytest.mark.parametrize("bad_spec", [
    None, {}, SimpleNamespace(chat_model_id="x", model_literal="y"),
    spec(chat_model_id=""), spec(model_literal=""), spec(model_literal="  "),
    spec(chat_model_id=7), spec(id=None), spec(support_functions=[]),
    spec(support_functions=(None,)),
])
def test_incomplete_model_spec_fails_closed_before_host_call(monkeypatch, bad_spec):
    monkeypatch.setattr(models_config, "internal_spec", lambda model: bad_spec)
    host = FakeHost()
    client = make_client(host)
    with pytest.raises(ModelUnmapped) as caught:
        list(send(client))
    assert caught.value.status_code == 400
    assert host.sent == []
    assert not client.lease_busy()


def test_missing_or_failing_internal_spec_is_model_unmapped(monkeypatch):
    host = FakeHost()
    client = make_client(host)
    monkeypatch.delattr(models_config, "internal_spec")
    with pytest.raises(ModelUnmapped):
        list(send(client))

    def broken(model):
        raise ValueError("must not be echoed: private token")

    monkeypatch.setattr(models_config, "internal_spec", broken, raising=False)
    with pytest.raises(ModelUnmapped) as caught:
        list(send(client))
    assert "private token" not in str(caught.value)
    assert host.sent == []


@pytest.mark.parametrize("conv, same", [("conv-1", True), ("conv-2", False)])
def test_nonblocking_account_lock_returns_409_busy_and_releases_on_close(conv, same):
    assert MAX_INFLIGHT_PER_ACCOUNT == YuanbaoClient.MAX_INFLIGHT_PER_ACCOUNT == 1
    host = FakeHost([{"type": "text", "msg": "running"}, {"type": "done"}])
    client = make_client(host)
    first = send(client)
    next(first)
    second = send(client, request("req-2", conv=conv))
    with pytest.raises(SessionBusyError) as caught:
        next(second)
    error = caught.value
    assert str(error).startswith("session_busy")
    assert error.status_code == 409
    assert error.headers == {"Retry-After": "1"}
    assert error.payload == {
        "error": "session_busy", "code": "session_busy", "reason": "busy",
        "same_conv": same, "retry_after_ms": 1000,
    }
    assert len(host.sent) == 1  # Busy is not queued, retried, or sent to a different host.
    first.close()
    assert host.readers[0].closed
    assert not client.lease_busy()
    assert list(send(client, request("req-3")))[-1] == Event("finish", reason="stop")


def test_lock_is_shared_across_client_instances_for_same_account():
    first = make_client(FakeHost([{"type": "text", "msg": "running"}]), account="offline-shared")
    other_host = FakeHost()
    other = make_client(other_host, account="offline-shared")
    stream = send(first)
    next(stream)
    with pytest.raises(SessionBusyError):
        list(send(other, request("req-2")))
    assert other_host.sent == []
    stream.close()
    assert not other.lease_busy()


def test_http_409_from_host_becomes_busy_without_echoing_error_body():
    host = FakeHost()
    host.send_error = HTTPError("http://127.0.0.1/chat", 409, "private", {}, io.BytesIO(b"private"))
    client = make_client(host)
    with pytest.raises(SessionBusyError) as caught:
        list(send(client))
    assert caught.value.status_code == 409
    assert str(caught.value).startswith("session_busy")
    assert "private" not in str(caught.value)
    assert not client.lease_busy()
    host.send_error.close()


def test_busy_error_sse_preserves_safe_409_metadata():
    raw = {"type": "error", "status": 409, "code": "session_busy", "reason": "conv_hold",
           "same_conv": False, "retry_after_ms": 8123, "message": "private"}
    client = make_client(FakeHost(["data: " + json.dumps(raw) + "\n\n"]))
    with pytest.raises(SessionBusyError) as caught:
        list(send(client))
    assert caught.value.payload["reason"] == "conv_hold"
    assert caught.value.payload["retry_after_ms"] == 8123
    assert "private" not in str(caught.value)


def test_exception_releases_lock_and_does_not_add_a_success_finish():
    def failed_reader():
        yield {"type": "text", "msg": "prefix"}
        raise OSError("offline read failed")

    host = FakeHost(failed_reader())
    client = make_client(host)
    stream = send(client)
    assert next(stream).delta == "prefix"
    with pytest.raises(OSError, match="offline read failed"):
        next(stream)
    assert not client.lease_busy()
    assert host.readers[0].closed


def test_abort_result_is_frozen_and_stop_acknowledgement_is_not_upstream_proof():
    host = FakeHost([{"type": "text", "msg": "running"}, {"type": "done"}])
    host.stop_result = {"ok": True, "mechanism": "site_cancel", "upstream_stopped": True}
    client = make_client(host)
    stream = send(client)
    next(stream)
    answer = client.abort("req-1")
    assert answer.status == "stopped"
    assert answer.mechanism == "site_cancel"
    assert answer.request_id == "req-1"
    assert answer.upstream_stopped is None
    assert answer.elapsed_ms >= 0
    assert 0 < host.stop_calls[0][1] <= 2.0
    assert client.abort("req-1") is answer
    assert len(host.stop_calls) == 1
    with pytest.raises(FrozenInstanceError):
        answer.status = "error"
    stream.close()
    assert client.abort("req-1") is answer


def test_unknown_done_and_expired_abort_tombstone(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: now[0])
    host = FakeHost([{"type": "done"}])
    client = make_client(host)
    assert client.abort("missing").status == "unknown_request"
    list(send(client))
    assert client.abort("req-1").status == "already_done"
    now[0] += 31.0
    assert client.abort("req-1").status == "unknown_request"
    assert host.stop_calls == []


@pytest.mark.parametrize("status", ["stopped", "already_done", "unknown_request", "unsupported", "timeout", "error"])
def test_abort_preserves_each_documented_status_without_inventing_upstream_success(status):
    host = FakeHost([{"type": "text", "msg": "running"}])
    host.stop_result = {"status": status}
    client = make_client(host)
    stream = send(client)
    next(stream)
    assert client.abort("req-1").status == status
    assert client.abort("req-1").upstream_stopped is None
    stream.close()


@pytest.mark.parametrize("host_error, expected", [
    (TimeoutError("private timeout detail"), "timeout"),
    (RuntimeError("private stop error"), "error"),
])
def test_abort_failures_are_honest_and_sanitized(host_error, expected):
    host = FakeHost([{"type": "text", "msg": "running"}])
    host.stop_error = host_error
    client = make_client(host)
    stream = send(client)
    next(stream)
    answer = client.abort("req-1")
    assert answer.status == expected
    assert "private" not in answer.detail
    assert answer.upstream_stopped is None
    stream.close()


def test_abort_unsupported_when_injected_host_has_no_stop_method():
    host = SimpleNamespace(send=lambda body: iter([{"type": "text", "msg": "running"}]))
    client = make_client(host)
    stream = send(client)
    next(stream)
    assert client.abort("req-1").status == "unsupported"
    assert client.abort("req-1", timeout_s=0).status == "timeout"
    stream.close()


def test_cancellation_has_no_extra_finish_and_releases_reader():
    host = FakeHost([{"type": "text", "msg": "prefix"}, {"type": "text", "msg": "DROP"}])
    client = make_client(host)
    cancel = threading.Event()
    stream = client.send(client.ensure_session("conv-1"), request(), cancel)
    assert next(stream) == Event("text", delta="prefix")
    cancel.set()
    assert list(stream) == []
    assert len(host.stop_calls) == 1
    assert host.readers[0].closed and not client.lease_busy()
    assert list(client.send(client.ensure_session("conv-1"), request("req-2"), cancel)) == []
    assert len(host.sent) == 1


def test_abandoning_event_iterator_stops_exact_request_before_releasing_reader():
    host = FakeHost([{"type": "text", "msg": "running"}, {"type": "done"}])
    client = make_client(host)
    stream = send(client)
    next(stream)
    stream.close()
    assert [request_id for request_id, _ in host.stop_calls] == ["req-1"]
    assert host.readers[0].closed and not client.lease_busy()


def test_stop_unsupported_done_is_truncation_not_verified_success():
    marker = {"type": "done", "stop": "unsupported"}
    assert map_yuanbao_event(marker) == {"type": "finish", "reason": "length"}
    client = make_client(FakeHost([{"type": "text", "msg": "partial"}, marker]))
    assert list(send(client)) == [Event("text", delta="partial"), Event("finish", reason="length")]


def test_cancel_after_terminal_text_does_not_emit_finish():
    host = FakeHost([{"type": "text", "msg": "last", "stopReason": "done"}])
    client = make_client(host)
    cancel = threading.Event()
    stream = client.send(client.ensure_session("conv-1"), request(), cancel)
    assert next(stream) == Event("text", delta="last")
    cancel.set()
    assert list(stream) == []
    assert len(host.stop_calls) == 1
    assert not client.lease_busy()


@pytest.mark.parametrize("code", ["challenge_required", "web_changed"])
def test_known_host_failures_stop_immediately_without_echoing_body_or_retry(code):
    host = FakeHost([{"type": "error", "code": code, "status": 403, "message": "private PII"}])
    client = make_client(host)
    with pytest.raises(YuanbaoError) as caught:
        list(send(client))
    assert caught.value.code == code
    assert "private" not in str(caught.value)
    assert len(host.sent) == 1
    assert not client.lease_busy()


@pytest.mark.parametrize("raw", [
    {"status": ["invalid"]}, {"status": "invalid"}, {"ok": False}, None,
    AbortResult("stopped", "wrong-request", upstream_stopped=True),
])
def test_invalid_stop_result_is_error_not_success(raw):
    host = FakeHost([{"type": "text", "msg": "running"}])
    host.stop_result = raw
    client = make_client(host)
    stream = send(client)
    next(stream)
    answer = client.abort("req-1")
    assert answer.status == "error"
    assert answer.upstream_stopped is None
    stream.close()


def test_defaults_remain_disabled_and_no_credentials_are_copied():
    config = build_config(object(), {"id": "offline", "enabled": True,
                                    "cookie": "private", "auth_token": "private"})
    assert config.enabled is False
    assert config.default_model == "yb-placeholder"
    assert not hasattr(config, "cookie") and not hasattr(config, "auth_token")
    host = FakeHost()
    client = YuanbaoClient(config, host=host)
    with pytest.raises(YuanbaoError, match="channel disabled"):
        list(send(client))
    assert host.sent == []
    with pytest.raises(TypeError):
        YuanbaoClient(config)  # No implicit host, browser, or direct-HTTP fallback.


def test_explicit_pool_reuses_clients_and_never_builds_a_disabled_host():
    built = []

    def factory(account_id):
        built.append(account_id)
        return FakeHost([{"type": "text", "msg": "prefix"}, {"type": "done"}])

    pool = build_pool(host_factory=factory)
    disabled = YuanbaoConfig(account_id="offline-pool")
    assert pool.all_busy() is False
    with pytest.raises(YuanbaoError, match="channel disabled"):
        pool.client_for(disabled)
    assert built == []
    config = replace(disabled, enabled=True)
    client = pool.client_for(config)
    assert pool.client_for(config) is client
    assert built == ["offline-pool"]
    stream = send(client)
    next(stream)
    assert pool.all_busy({"offline-pool"}) is True
    assert pool.all_busy({"someone-else"}) is False
    with pytest.raises(SessionBusyError):
        pool.client_for(replace(config, default_model="yb-other-placeholder"))
    stream.close()
    pool.close()
    assert pool.all_busy() is False
    with pytest.raises(YuanbaoError, match="channel disabled"):
        list(send(client, request("req-2")))
