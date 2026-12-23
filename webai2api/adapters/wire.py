"""Opt-in Event v2 -> OpenAI SSE encoding; existing clients are not switched here.

The public wire type is ``str`` (as consumed by the current gateway).  Its wire
bytes are UTF-8, including exactly two LF characters after each frame.  Only
``SseWriter`` adds SSE envelopes; ``serialize_chunk`` only serializes JSON.

Semantic usage precedes finish, or is attached to the finish Event.  A complete
``chunk`` is an escape hatch for frame-local metadata/deltas: it is never given
an extra role frame or rewritten using the writer's id/created/model defaults.
Content deduplication, reasoning promotion and keepalive throttling belong to
adapters, not this encoder.  This module does not read or enable ``wire_mode``.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from ..transport import Event, normalize_event


@dataclass(frozen=True, slots=True)
class WireProfile:
    """Byte-level choices for generated chunks; mapping insertion order matters."""

    name: str
    separators: tuple[str, str] | None = None
    ensure_ascii: bool = False
    chunk_extra: Mapping[str, Any] = field(default_factory=dict)
    choice_extra: Mapping[str, Any] = field(default_factory=dict)
    usage_choices: Literal["single", "empty"] = "single"
    usage_with_finish: bool = False
    emit_done: bool = True


DEEPSEEK_PROFILE = WireProfile(
    name="deepseek",
    separators=(",", ":"),
    chunk_extra={"system_fingerprint": ""},
    choice_extra={"logprobs": None},
    usage_choices="empty",
)
CHATGLM_PROFILE = WireProfile(name="chatglm")
KIMI_PROFILE = WireProfile(name="kimi")
QWEN_PROFILE = WireProfile(name="qwen")
OPENAI_COMPAT_PROFILE = WireProfile(name="openai_compat", usage_with_finish=True)
PSEUDO_PROFILE = WireProfile(name="pseudo", usage_with_finish=True, emit_done=False)

PROFILES = {
    profile.name: profile
    for profile in (
        DEEPSEEK_PROFILE,
        CHATGLM_PROFILE,
        KIMI_PROFILE,
        QWEN_PROFILE,
        OPENAI_COMPAT_PROFILE,
        PSEUDO_PROFILE,
    )
}

_CHUNK_KEYS = ("id", "object", "created", "model")
_CHOICE_KEYS = ("index", "delta", "finish_reason")


def _ordered_fields(
    source: Mapping[str, Any],
    first: tuple[str, ...],
    extras: Mapping[str, Any],
    last: tuple[str, ...] = (),
) -> dict:
    """Order an envelope without adding absent fields or mutating nested data."""
    result = {key: source[key] for key in first if key in source}
    for key in extras:
        if key in source and key not in result and key not in last:
            result[key] = source[key]
    for key, value in source.items():
        if key not in result and key not in last:
            result[key] = value
    for key in last:
        if key in source:
            result[key] = source[key]
    return result


def serialize_chunk(frame: Mapping[str, Any], profile: WireProfile) -> str:
    """Serialize JSON with stable envelope/choice ordering and profile spacing.

    Order is id, object, created, model, extras, choices, usage (when present),
    and index, delta, finish_reason, extras inside each choice.  Full chunks
    retain all field values (including dynamic created/system_fingerprint),
    absent fields stay absent, and delta/tool-call key order is not changed.
    """
    ordered = _ordered_fields(
        frame, _CHUNK_KEYS, profile.chunk_extra, ("choices", "usage")
    )
    if isinstance(ordered.get("choices"), list):
        ordered["choices"] = [
            _ordered_fields(choice, _CHOICE_KEYS, profile.choice_extra)
            if isinstance(choice, Mapping) else choice
            for choice in ordered["choices"]
        ]
    return json.dumps(
        ordered, ensure_ascii=profile.ensure_ascii, separators=profile.separators
    )


class SseWriter:
    """The sole Event v2 SSE framer, with idempotent normal termination.

    ``finish()`` emits a missing finish chunk and (only if enabled) one DONE.
    A complete chunk carrying finish_reason suppresses the synthetic finish
    chunk at EOF.  Error Events terminate in-band without DONE; cancellation
    emits nothing.  Raw chunks are not content/usage deduplicated: their frame
    boundaries and payloads are explicit, unlike synthesized semantic frames.
    """

    def __init__(
        self,
        profile: WireProfile,
        *,
        model: str = "",
        completion_id: str | None = None,
        created: int | None = None,
    ) -> None:
        self.profile = profile
        self.model = model
        self.completion_id = (
            completion_id if completion_id is not None
            else f"chatcmpl-{uuid.uuid4().hex[:24]}"
        )
        self.created = int(time.time()) if created is None else created
        self.started = False
        self.usage_emitted = False
        self._terminal_emitted = False
        self._finish_emitted = False
        self._closed = False
        self._pending_usage: dict | None = None
        self._tool_index = 0

    @property
    def terminal_emitted(self) -> bool:
        """Whether this writer emitted DONE (False for pseudo/error/cancel)."""
        return self._terminal_emitted

    def _data(self, frame: Mapping[str, Any]) -> str:
        return f"data: {serialize_chunk(frame, self.profile)}\n\n"

    def _chunk(
        self,
        delta: dict,
        *,
        reason: str | None = None,
        usage: dict | None = None,
        usage_only: bool = False,
    ) -> str:
        choice = {"index": 0, "delta": delta, "finish_reason": reason}
        for key, value in self.profile.choice_extra.items():
            if key not in choice:
                choice[key] = value
        frame = {
            "id": self.completion_id,
            "object": "chat.completion.chunk",
            "created": self.created,
            "model": self.model,
        }
        for key, value in self.profile.chunk_extra.items():
            if key not in frame and key not in ("choices", "usage"):
                frame[key] = value
        frame["choices"] = (
            [] if usage_only and self.profile.usage_choices == "empty" else [choice]
        )
        if usage is not None:
            frame["usage"] = usage
        return self._data(frame)

    def _start(self) -> list[str]:
        if self.started:
            return []
        self.started = True
        return [self._chunk({"role": "assistant", "content": ""})]

    def _remember_usage(self, usage: dict | None) -> None:
        if usage is not None and not self.usage_emitted and self._pending_usage is None:
            self._pending_usage = dict(usage)

    def _usage_frames(self) -> list[str]:
        if self.usage_emitted or self._pending_usage is None:
            return []
        self.usage_emitted = True
        return [self._chunk({}, usage=self._pending_usage, usage_only=True)]

    def _tool_frames(self, calls: list) -> list[str]:
        indexed = []
        for call in calls:
            if not isinstance(call, dict):
                continue
            index = call.get("index", self._tool_index)
            if not isinstance(index, int) or index < 0:
                index = self._tool_index
            self._tool_index = max(self._tool_index, index + 1)
            indexed.append({"index": index, **{k: v for k, v in call.items() if k != "index"}})
        if not indexed:
            return []
        frames = self._start()
        if self.profile.name != "deepseek":
            frames.append(self._chunk({"tool_calls": indexed}))
            return frames
        # DeepSeek's complete-call representation is id/name then arguments.
        # Other providers can choose their grouping with separate Events; exact
        # upstream tool fragments always use Event(type="chunk", frame=...).
        for call in indexed:
            function = call.get("function") or {}
            arguments = function.get("arguments", "")
            frames.append(self._chunk({
                "role": "assistant",
                "tool_calls": [{
                    "index": call["index"],
                    "id": call.get("id", ""),
                    "type": call.get("type", "function"),
                    "function": {"name": function.get("name", ""), "arguments": ""},
                }],
            }))
            frames.append(self._chunk({"tool_calls": [{
                "index": call["index"],
                "function": {"arguments": arguments},
            }]}))
        return frames

    def feed(self, raw: Event | dict) -> list[str]:
        """Encode one event; ignore unknown types and events after termination."""
        ev = normalize_event(raw)
        if ev is None or self._closed:
            return []
        if ev.type == "finish":
            if ev.reason == "cancelled":
                return self.finish("cancelled")
            if ev.reason == "error":
                return self.feed(Event("error", delta=ev.delta, meta=ev.meta))
            self._remember_usage(ev.usage)
            return self.finish(ev.reason or "stop")
        if ev.type == "error":
            error = dict(ev.meta or {})
            error.setdefault("message", ev.delta or "上游错误")
            error.setdefault("type", "upstream_error")
            self._closed = True
            return [self._data({"error": error})]
        if ev.type == "keepalive":
            # Prefix every line, so a multiline comment cannot inject data.
            lines = (ev.delta or "keepalive").splitlines()
            return ["".join(f": {line}\n" for line in lines) + "\n"]
        if ev.type == "chunk":
            if ev.frame is None:
                return []
            self.started = True
            if ev.frame.get("usage") is not None:
                self.usage_emitted = True
            for choice in ev.frame.get("choices") or []:
                if isinstance(choice, dict) and choice.get("finish_reason") is not None:
                    self._finish_emitted = True
            if ev.frame.get("error"):
                self._closed = True
            return [self._data(ev.frame)]
        if ev.type == "usage":
            self._remember_usage(ev.usage)
            if self.profile.usage_with_finish or self.usage_emitted or self._pending_usage is None:
                return []
            return self._start() + self._usage_frames()
        if ev.type == "native_tool_calls":
            return self._tool_frames(ev.calls or [])
        if ev.type in ("text", "reasoning") and ev.delta:
            key = "content" if ev.type == "text" else "reasoning_content"
            return self._start() + [self._chunk({key: ev.delta})]
        return []

    def finish(self, reason: str = "stop") -> list[str]:
        """Close a normal stream once; never use a finally block to call this."""
        if self._closed:
            return []
        if reason == "cancelled":
            self._closed = True
            return []
        if reason == "error":
            return self.feed(Event("error"))
        frames = []
        if not self._finish_emitted:
            frames.extend(self._start())
            usage = None
            if self.profile.usage_with_finish and not self.usage_emitted:
                usage = self._pending_usage
            elif not self.profile.usage_with_finish:
                frames.extend(self._usage_frames())
            frames.append(self._chunk({}, reason=reason or "stop", usage=usage))
            if usage is not None:
                self.usage_emitted = True
            self._finish_emitted = True
        if self.profile.emit_done and not self._terminal_emitted:
            frames.append("data: [DONE]\n\n")
            self._terminal_emitted = True
        self._closed = True
        return frames


def iter_sse(
    events: Iterable[Event | dict],
    profile: WireProfile,
    *,
    model: str = "",
    completion_id: str | None = None,
    created: int | None = None,
) -> Iterator[str]:
    """Encode events, closing only at normal EOF (not on raise/cancel/close)."""
    writer = SseWriter(
        profile, model=model, completion_id=completion_id, created=created
    )
    for ev in events:
        yield from writer.feed(ev)
    yield from writer.finish()


class WireProfileMismatch(RuntimeError):
    """A profile's canonical encoding differs from its hard-coded wire bytes."""


# Independent literals, not values generated with serialize_chunk/iter_sse.
# Sharing one expected tuple for GLM/Kimi/Qwen is intentional: their byte-level
# framing is identical for this canonical Event script.
_SELF_DEFAULT = (
    'data: {"id": "chatcmpl-wire-selfcheck", "object": "chat.completion.chunk", "created": 1700000000, "model": "wire-selfcheck", "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": null}]}\n\n',
    'data: {"id": "chatcmpl-wire-selfcheck", "object": "chat.completion.chunk", "created": 1700000000, "model": "wire-selfcheck", "choices": [{"index": 0, "delta": {"content": "你好"}, "finish_reason": null}]}\n\n',
    'data: {"id": "chatcmpl-wire-selfcheck", "object": "chat.completion.chunk", "created": 1700000000, "model": "wire-selfcheck", "choices": [{"index": 0, "delta": {}, "finish_reason": null}], "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}}\n\n',
    'data: {"id": "chatcmpl-wire-selfcheck", "object": "chat.completion.chunk", "created": 1700000000, "model": "wire-selfcheck", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}\n\n',
    'data: [DONE]\n\n',
)
_SELF_DEEPSEEK = (
    'data: {"id":"chatcmpl-wire-selfcheck","object":"chat.completion.chunk","created":1700000000,"model":"wire-selfcheck","system_fingerprint":"","choices":[{"index":0,"delta":{"role":"assistant","content":""},"finish_reason":null,"logprobs":null}]}\n\n',
    'data: {"id":"chatcmpl-wire-selfcheck","object":"chat.completion.chunk","created":1700000000,"model":"wire-selfcheck","system_fingerprint":"","choices":[{"index":0,"delta":{"content":"你好"},"finish_reason":null,"logprobs":null}]}\n\n',
    'data: {"id":"chatcmpl-wire-selfcheck","object":"chat.completion.chunk","created":1700000000,"model":"wire-selfcheck","system_fingerprint":"","choices":[],"usage":{"prompt_tokens":1,"completion_tokens":2,"total_tokens":3}}\n\n',
    'data: {"id":"chatcmpl-wire-selfcheck","object":"chat.completion.chunk","created":1700000000,"model":"wire-selfcheck","system_fingerprint":"","choices":[{"index":0,"delta":{},"finish_reason":"stop","logprobs":null}]}\n\n',
    'data: [DONE]\n\n',
)
_SELF_COMBINED = (
    _SELF_DEFAULT[0],
    _SELF_DEFAULT[1],
    'data: {"id": "chatcmpl-wire-selfcheck", "object": "chat.completion.chunk", "created": 1700000000, "model": "wire-selfcheck", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}}\n\n',
    'data: [DONE]\n\n',
)
_SELF_EXPECTED = {
    "deepseek": _SELF_DEEPSEEK,
    "chatglm": _SELF_DEFAULT,
    "kimi": _SELF_DEFAULT,
    "qwen": _SELF_DEFAULT,
    "openai_compat": _SELF_COMBINED,
    "pseudo": _SELF_COMBINED[:-1],
}


def selfcheck(profile: WireProfile) -> None:
    """Check each canonical frame's UTF-8 bytes, raising on any drift."""
    expected = _SELF_EXPECTED.get(profile.name)
    if expected is None:
        raise WireProfileMismatch(f"unknown wire profile: {profile.name}")
    actual = list(iter_sse(
        (
            Event("text", delta="你好"),
            Event("usage", usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}),
            Event("finish", reason="stop"),
        ),
        profile,
        model="wire-selfcheck",
        completion_id="chatcmpl-wire-selfcheck",
        created=1700000000,
    ))
    if len(actual) != len(expected):
        raise WireProfileMismatch(
            f"{profile.name}: expected {len(expected)} frames, got {len(actual)}"
        )
    for index, (frame, frozen) in enumerate(zip(actual, expected)):
        if frame.encode("utf-8") != frozen.encode("utf-8"):
            raise WireProfileMismatch(f"{profile.name}: frame {index} byte mismatch")
