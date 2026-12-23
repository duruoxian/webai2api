"""Event-facing Yuanbao scaffold, driven only by an explicitly supplied host.

The host bridge below is an offline seam, not an implementation of the P4.5
BrowserSessionHost RPC client. It owns no credentials, sockets, or state files.
Candidate site fields remain unverified until Phase 0 supplies real fixtures.
"""
from __future__ import annotations

import codecs
import json
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from logging import Logger
from typing import Literal, Protocol
from weakref import WeakValueDictionary

from ... import models_config
from ...transport import Event, normalize_event
from .config import (
    ABORT_TOMBSTONE_S, MAX_INFLIGHT_PER_ACCOUNT, ModeSelectionError,
    YuanbaoConfig, select_model_mode,
)

AbortStatus = Literal[
    "stopped", "already_done", "unknown_request", "unsupported", "timeout", "error"
]
_ABORT_STATUSES = frozenset(AbortStatus.__args__)
_MAX_FRAME_CHARS = 1_048_576


@dataclass(frozen=True, slots=True)
class AbortResult:
    status: AbortStatus
    request_id: str
    mechanism: str = ""
    upstream_stopped: bool | None = None
    elapsed_ms: int = 0
    detail: str = ""


class YuanbaoError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502,
                 code: str = "yuanbao_error") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class ModelUnmapped(YuanbaoError):
    def __init__(self) -> None:
        super().__init__(
            "model_unmapped: Yuanbao requires a complete models_config.internal_spec",
            status_code=400, code="model_unmapped",
        )


class SessionBusyError(YuanbaoError):
    """409 metadata for the later gateway integration; never a cooldown signal."""

    def __init__(self, *, reason: str = "busy", same_conv: bool = False,
                 retry_after_ms: int = 1000) -> None:
        reason = reason if isinstance(reason, str) and reason in {"busy", "conv_hold"} else "busy"
        super().__init__(f"session_busy: {reason}", status_code=409, code="session_busy")
        self.reason = reason
        self.same_conv = same_conv is True
        self.retry_after_ms = max(1, int(retry_after_ms))
        self.headers = {"Retry-After": "1"}
        self.payload = {
            "error": "session_busy", "code": "session_busy", "reason": reason,
            "same_conv": self.same_conv, "retry_after_ms": self.retry_after_ms,
        }


def _busy_error(raw: Mapping) -> SessionBusyError:
    delay = raw.get("retry_after_ms")
    if not isinstance(delay, int) or isinstance(delay, bool):
        delay = 1000
    return SessionBusyError(
        reason=raw.get("reason"), same_conv=raw.get("same_conv") is True,
        retry_after_ms=delay,
    )


@dataclass(frozen=True, slots=True)
class YuanbaoSession:
    # Supplied by the caller/gateway, never recomputed from messages here.
    conv_key: str
    resume: bool = field(default=False, init=False)


class YuanbaoHost(Protocol):
    """Explicit bridge seam for decoded frames or an iterable of SSE chunks.

    A future authenticated RPC bridge must supply this interface. Its abort
    implementation must respect timeout_s; this scaffold never opens a socket.
    """

    def send(self, body: dict) -> Iterable[object]: ...

    def abort(self, request_id: str, *, timeout_s: float) -> Mapping: ...


def _has_finish_marker(raw: Mapping) -> bool:
    # stopReason's *value* neither chooses a branch nor becomes finish.reason.
    return raw.get("type") == "done" or raw.get("done") is True or "stopReason" in raw


def _finish_reason(raw: Mapping) -> str:
    return "length" if raw.get("type") == "done" and raw.get("stop") == "unsupported" else "stop"


def map_yuanbao_event(raw) -> dict | None:
    """Map candidate site fields and the shared host's five-event vocabulary.

    A text frame carrying a terminal marker keeps its text; send() then emits
    finish once. Unknown types without a terminal marker are simply dropped.
    """
    if not isinstance(raw, Mapping):
        return None
    typ = raw.get("type")
    key = ""
    kind = ""
    if typ == "think":
        kind, key = "reasoning", "content"
    elif typ == "text":
        kind, key = "text", "msg"
    elif typ == "reasoning":
        kind, key = "reasoning", "content"
    elif typ == "delta":
        kind, key = "text", "content"
    if kind:
        delta = raw.get(key)
        if isinstance(delta, str):
            return {"type": kind, "delta": delta}
    if _has_finish_marker(raw):
        return {"type": "finish", "reason": _finish_reason(raw)}
    return None


def _decode_frame(data: list[str]) -> dict | None:
    text = "\n".join(data)
    if text.strip() == "[DONE]":
        return {"type": "done"}
    try:
        raw = json.loads(text)
    except (ValueError, TypeError):
        return None
    return raw if isinstance(raw, dict) else None


def _iter_frames(source: Iterable[object]) -> Iterator[Mapping]:
    """Decode SSE boundaries (including split UTF-8, CRLF and an EOF tail)."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buffer = ""
    data: list[str] = []
    data_chars = 0

    def line_event(line: str):
        nonlocal data_chars
        line = line.removesuffix("\r")
        if not line:
            event = _decode_frame(data) if data else None
            data.clear()
            data_chars = 0
            return event
        if line.startswith("data:"):
            value = line[5:].removeprefix(" ")
            data_chars += len(value)
            if data_chars > _MAX_FRAME_CHARS:
                raise YuanbaoError("yuanbao relay frame too large")
            data.append(value)
        return None

    for chunk in source:
        if isinstance(chunk, Mapping):
            yield chunk
            continue
        if isinstance(chunk, bytes):
            buffer += decoder.decode(chunk)
        elif isinstance(chunk, str):
            buffer += chunk
        else:
            continue
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            event = line_event(line)
            if event is not None:
                yield event
        if len(buffer) + data_chars > _MAX_FRAME_CHARS:
            raise YuanbaoError("yuanbao relay frame too large")
    buffer += decoder.decode(b"", final=True)
    if buffer:
        event = line_event(buffer)
        if event is not None:
            yield event
    if data:
        event = _decode_frame(data)
        if event is not None:
            yield event


class _AccountState:
    def __init__(self) -> None:
        self.account_lock = threading.Lock()
        self.guard = threading.Lock()
        self.abort_lock = threading.Lock()
        self.active_request = ""
        self.active_conv = ""
        self.active_owner = None
        self.done: dict[str, float] = {}
        self.abort_results: dict[str, AbortResult] = {}

    def prune(self) -> None:
        # Caller holds guard. Weak registry + expiring tombstones avoid a cache
        # retaining accounts or completed request IDs indefinitely.
        now = time.monotonic()
        for request_id, expires in list(self.done.items()):
            if expires <= now:
                self.done.pop(request_id, None)
                self.abort_results.pop(request_id, None)


_ACCOUNT_STATES: WeakValueDictionary[str, _AccountState] = WeakValueDictionary()
_STATES_LOCK = threading.Lock()


def _account_state(account_id: str) -> _AccountState:
    with _STATES_LOCK:
        state = _ACCOUNT_STATES.get(account_id)
        if state is None:
            state = _AccountState()
            _ACCOUNT_STATES[account_id] = state
        return state


class YuanbaoClient:
    provider = provider_id = "yuanbao"
    native_tools = False
    supports_image = False
    MAX_INFLIGHT_PER_ACCOUNT = MAX_INFLIGHT_PER_ACCOUNT

    def __init__(self, config: YuanbaoConfig, logger: Logger | None = None, *,
                 host: YuanbaoHost) -> None:
        if not config.account_id.strip():
            raise ValueError("account_id required")
        if host is None:
            raise ValueError("explicit Yuanbao host required")
        self.config = config
        self.logger = logger
        self._host = host  # Borrowed: close() must not destroy a shared host.
        self._state = _account_state(config.account_id)
        self._account_lock = self._state.account_lock
        self._owner = object()
        self._closed = False

    def ensure_session(self, conv_key: str) -> YuanbaoSession:
        if not isinstance(conv_key, str) or not conv_key.strip():
            raise ValueError("gateway conv_key required")
        return YuanbaoSession(conv_key=conv_key)

    def lease_busy(self) -> bool:
        return self._account_lock.locked()

    def _body(self, session: YuanbaoSession, req: Mapping, request_id: str) -> dict:
        model = req.get("model") or self.config.default_model
        resolver = getattr(models_config, "internal_spec", None)
        if not isinstance(model, str) or not callable(resolver):
            raise ModelUnmapped()
        try:
            spec = resolver(model)
            internal_id = spec.id
            model_literal = spec.model_literal
            # Preserve the strict legacy scaffold contract at its host seam.
            if not isinstance(spec.support_functions, tuple):
                raise ModelUnmapped()
            chat_model_id, functions = select_model_mode(spec, req.get("reasoning_effort"))
        except ModeSelectionError as exc:
            if exc.code == "unsupported_reasoning_effort":
                raise YuanbaoError(str(exc), status_code=400, code=exc.code) from None
            raise ModelUnmapped() from None
        except Exception:
            raise ModelUnmapped() from None
        # id may legitimately be empty: this provider needs the *two* named
        # fields, not internal_id()'s unsafe external-name passthrough.
        if not (
            isinstance(internal_id, str)
            and isinstance(chat_model_id, str) and chat_model_id.strip()
            and isinstance(model_literal, str) and model_literal.strip()
            and isinstance(functions, tuple)
            and all(isinstance(item, str) for item in functions)
        ):
            raise ModelUnmapped()
        prompt = req.get("prompt", "")
        if not isinstance(prompt, str):
            raise ValueError("plain-text prompt required")
        supplied_conv = req.get("_wapi_conv_key", session.conv_key)
        if supplied_conv != session.conv_key:
            raise ValueError("gateway conv_key mismatch")
        return {
            "req_id": request_id, "conv_key": session.conv_key, "prompt": prompt,
            "model": model_literal, "chatModelId": chat_model_id,
            "supportFunctions": list(functions),
        }

    def send(self, session: YuanbaoSession, req: Mapping,
             cancel=None) -> Iterator[Event]:
        """One attempt only; no rotation, replay, credential export or wire SSE.

        req carries model/prompt and the gateway's _wapi_request_id. EOF without
        an explicit terminal marker yields finish(length), not a success claim.
        Consumers abandoning a stream must close the iterator to release it.
        """
        if self._closed or not self.config.enabled:
            raise YuanbaoError("yuanbao channel disabled", status_code=503,
                               code="channel_disabled")
        if not isinstance(session, YuanbaoSession) or not session.conv_key.strip():
            raise ValueError("YuanbaoSession required")
        if not isinstance(req, Mapping):
            raise TypeError("request mapping required")
        request_id = req.get("_wapi_request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("gateway _wapi_request_id required")
        if cancel is not None and cancel.is_set():
            return
        if not self._account_lock.acquire(blocking=False):
            with self._state.guard:
                same_conv = self._state.active_conv == session.conv_key
            raise SessionBusyError(same_conv=same_conv)
        source = iterator = None
        registered = False
        finish = None
        try:
            body = self._body(session, req, request_id)
            with self._state.guard:
                self._state.prune()
                if request_id in self._state.done:
                    raise ValueError("request_id already completed")
                self._state.active_request = request_id
                self._state.active_conv = session.conv_key
                self._state.active_owner = self._owner
                registered = True
            source = self._host.send(body)
            iterator = iter(source)
            for raw in _iter_frames(iterator):
                if cancel is not None and cancel.is_set():
                    self.abort(request_id)
                    return
                if raw.get("type") == "error":
                    if (raw.get("status") == 409 or raw.get("code") == "session_busy"
                            or raw.get("error") == "session_busy"):
                        raise _busy_error(raw)
                    code = raw.get("code")
                    code = (code if isinstance(code, str) and code in {"challenge_required", "web_changed"}
                            else "relay_error")
                    status = raw.get("status")
                    if not isinstance(status, int) or isinstance(status, bool) or not 400 <= status <= 599:
                        status = 502
                    # Never echo a raw host error body (it may contain PII).
                    raise YuanbaoError(f"yuanbao {code}", status_code=status, code=code)
                event = normalize_event(map_yuanbao_event(raw))
                if event is not None and event.type != "finish":
                    yield event
                if cancel is not None and cancel.is_set():
                    self.abort(request_id)
                    return
                if _has_finish_marker(raw):
                    finish = Event(type="finish", reason=_finish_reason(raw))
                    break
            else:
                if cancel is not None and cancel.is_set():
                    self.abort(request_id)
                    return
                finish = Event(type="finish", reason="length")
        except GeneratorExit:
            # Closing the transport iterator is request cancellation, not just
            # reader cleanup. The injected host owns its actual stop mechanism.
            if registered and finish is None:
                self.abort(request_id)
            raise
        except SessionBusyError:
            raise
        except Exception as exc:
            if getattr(exc, "status_code", getattr(exc, "code", None)) == 409:
                detail = getattr(exc, "detail", {})
                raise _busy_error(detail if isinstance(detail, Mapping) else {}) from None
            raise
        finally:
            # Close the reader even when the consumer closes at a yielded delta.
            closed: set[int] = set()
            for resource in (iterator, source):
                close = getattr(resource, "close", None)
                if callable(close) and id(resource) not in closed:
                    closed.add(id(resource))
                    try:
                        close()
                    except Exception:
                        pass
            if registered:
                with self._state.guard:
                    self._state.active_request = ""
                    self._state.active_conv = ""
                    self._state.active_owner = None
                    self._state.done[request_id] = time.monotonic() + ABORT_TOMBSTONE_S
            self._account_lock.release()
        # Release before yielding finish, even if the caller breaks on it.
        if finish is not None:
            yield finish

    def abort(self, request_id: str, *, timeout_s: float = 2.0) -> AbortResult:
        """Idempotent stop acknowledgement, not proof that upstream has stopped."""
        started = time.monotonic()

        def result(status: AbortStatus, *, mechanism: str = "", detail: str = ""):
            return AbortResult(
                status=status, request_id=request_id, mechanism=mechanism,
                upstream_stopped=None,
                elapsed_ms=max(0, round((time.monotonic() - started) * 1000)),
                detail=detail,
            )

        if timeout_s <= 0:
            return result("timeout")
        if not self._state.abort_lock.acquire(timeout=timeout_s):
            return result("timeout")
        try:
            with self._state.guard:
                self._state.prune()
                cached = self._state.abort_results.get(request_id)
                if cached is not None:
                    return cached
                if request_id in self._state.done:
                    return result("already_done")
                if self._state.active_request != request_id or not request_id:
                    return result("unknown_request")
            stop = getattr(self._host, "abort", None)
            if not callable(stop):
                return result("unsupported")
            remaining = timeout_s - (time.monotonic() - started)
            if remaining <= 0:
                return result("timeout")
            try:
                raw = stop(request_id, timeout_s=remaining)
            except TimeoutError:
                return result("timeout")
            except Exception as exc:
                status = getattr(exc, "status_code", getattr(exc, "code", None))
                if status == 404:
                    return result("unknown_request")
                if status == 501:
                    return result("unsupported")
                return result("error", detail="host stop failed")
            if not isinstance(raw, (Mapping, AbortResult)):
                return result("error", detail="invalid host stop result")
            status = raw.status if isinstance(raw, AbortResult) else raw.get("status")
            mechanism = raw.mechanism if isinstance(raw, AbortResult) else raw.get("mechanism", "")
            if isinstance(raw, AbortResult) and raw.request_id != request_id:
                return result("error", detail="host stop request mismatch")
            if isinstance(raw, Mapping) and status is None and raw.get("ok") is True:
                status = "stopped"
            if not isinstance(status, str) or status not in _ABORT_STATUSES:
                return result("error", detail="invalid host stop status")
            answer = result(status, mechanism=mechanism if isinstance(mechanism, str) else "")
            if status in {"stopped", "already_done"}:
                with self._state.guard:
                    self._state.abort_results[request_id] = answer
            return answer
        finally:
            self._state.abort_lock.release()

    def close(self) -> None:
        self._closed = True
        with self._state.guard:
            request_id = (
                self._state.active_request
                if self._state.active_owner is self._owner else ""
            )
        if request_id:
            self.abort(request_id)
