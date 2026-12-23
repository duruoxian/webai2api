"""Event v2 and the opt-in writer, without gateway/adapter call-site changes."""
from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import fields, replace

import pytest

from webai2api.adapters import wire
from webai2api.adapters.wire import (
    CHATGLM_PROFILE,
    DEEPSEEK_PROFILE,
    OPENAI_COMPAT_PROFILE,
    PROFILES,
    PSEUDO_PROFILE,
    SseWriter,
    WireProfile,
    iter_sse,
    serialize_chunk,
)
from webai2api.transport import EVENT_TYPES, Event, normalize_event

META = {"model": "wire-model", "completion_id": "chatcmpl-fixed", "created": 1700000000}
USAGE = {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}
DONE = "data: [DONE]\n\n"
CALL = {
    "id": "call-fixed",
    "type": "function",
    "function": {"name": "lookup", "arguments": '{"city":"杭州"}'},
}


def writer(profile=CHATGLM_PROFILE):
    return SseWriter(profile, **META)


def objects(frames):
    return [json.loads(frame[6:-2]) for frame in frames if frame.startswith("data: {")]


def chunk(delta=None, reason=None, **extra):
    return {
        "id": META["completion_id"],
        "object": "chat.completion.chunk",
        "created": META["created"],
        "model": META["model"],
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": reason}],
        **extra,
    }


def test_event_v2_keeps_old_constructor_defaults_and_type_order():
    ev = Event("text", "hello", None, "")
    assert ev.usage is ev.frame is ev.meta is None
    assert EVENT_TYPES[:4] == ("text", "reasoning", "native_tool_calls", "finish")
    assert set(EVENT_TYPES[4:]) == {"usage", "chunk", "keepalive", "error"}
    assert [f.name for f in fields(WireProfile)] == [
        "name", "separators", "ensure_ascii", "chunk_extra", "choice_extra",
        "usage_choices", "usage_with_finish", "emit_done",
    ]


@pytest.mark.parametrize("kind", EVENT_TYPES)
def test_normalize_all_known_events_and_identity(kind):
    original = Event(kind)
    assert normalize_event(original) is original
    ev = normalize_event({
        "type": kind, "delta": "你好", "calls": (CALL,), "reason": "cancelled",
        "usage": USAGE, "frame": chunk(), "meta": {"message": "failed"},
    })
    assert ev == Event(kind, "你好", [CALL], "cancelled", USAGE, chunk(), {"message": "failed"})
    assert ev.usage is not USAGE


@pytest.mark.parametrize("raw", [None, "garbage", [], 1, {}, {"type": "new"}, Event("new")])
def test_unknown_event_dropped(raw):
    assert normalize_event(raw) is None
    assert writer().feed(raw) == []


def test_normalize_bad_optional_fields_and_legacy_delta_coercion():
    ev = normalize_event({"type": "text", "delta": 12, "calls": "x", "usage": [], "frame": "x", "meta": 7})
    assert ev == Event("text", delta="12")


def test_serialize_fixed_key_order_and_profile_extras_without_mutation():
    profile = WireProfile(
        name="test", chunk_extra={"z_extra": "default", "a_extra": "default"},
        choice_extra={"z_choice": None, "a_choice": None},
    )
    frame = {
        "usage": {}, "choices": [{
            "a_choice": 2, "finish_reason": None, "z_choice": 1,
            "delta": {"content": "你好", "role": "assistant"}, "index": 0,
        }],
        "a_extra": "a", "model": "m", "created": 1,
        "z_extra": "z", "object": "chat.completion.chunk", "id": "i",
    }
    before = copy.deepcopy(frame)
    actual = serialize_chunk(frame, profile)
    assert actual == (
        '{"id": "i", "object": "chat.completion.chunk", "created": 1, "model": "m", '
        '"z_extra": "z", "a_extra": "a", "choices": [{"index": 0, '
        '"delta": {"content": "你好", "role": "assistant"}, "finish_reason": null, '
        '"z_choice": 1, "a_choice": 2}], "usage": {}}'
    )
    assert frame == before
    assert "usage" not in json.loads(serialize_chunk(chunk(), profile))


def test_serialize_complete_chunk_does_not_add_absent_profile_fields():
    frame = {"id": "i", "choices": [{"delta": {"content": "x"}}], "vendor": {"a": 1}}
    assert json.loads(serialize_chunk(frame, DEEPSEEK_PROFILE)) == frame


def test_ensure_ascii_and_compact_separators():
    profile = replace(CHATGLM_PROFILE, separators=(",", ":"), ensure_ascii=True)
    actual = serialize_chunk(chunk({"content": "你好"}), profile)
    assert r"\u4f60\u597d" in actual
    assert ": " not in actual and ", " not in actual


def test_role_once_reasoning_is_not_promoted_and_text_is_not_deduplicated():
    w = writer()
    assert w.feed(Event("text")) == []
    frames = w.feed(Event("reasoning", delta="想"))
    frames += w.feed(Event("text", delta="重复"))
    frames += w.feed(Event("text", delta="重复"))
    deltas = [obj["choices"][0]["delta"] for obj in objects(frames)]
    assert deltas == [
        {"role": "assistant", "content": ""}, {"reasoning_content": "想"},
        {"content": "重复"}, {"content": "重复"},
    ]
    assert w.started and not w.terminal_emitted


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_normal_eof_generates_finish_and_only_profile_enabled_done(profile):
    frames = list(iter_sse([Event("text", delta="hello")], profile, **META))
    assert frames.count(DONE) == int(profile.emit_done)
    assert objects(frames)[-1]["choices"][0]["finish_reason"] == "stop"
    assert len(frames) == 3 + int(profile.emit_done)


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_missing_done_after_explicit_chunk_finish_adds_only_done(profile):
    w = writer(profile)
    frame = chunk(reason="length")
    encoded = w.feed(Event("chunk", frame=frame))
    assert len(encoded) == 1
    assert json.loads(encoded[0][6:]) == frame
    assert w.finish() == ([DONE] if profile.emit_done else [])
    assert w.terminal_emitted is profile.emit_done
    assert w.finish() == []


@pytest.mark.parametrize("reason", ["stop", "length", "tool_calls"])
def test_explicit_finish_and_eof_are_idempotent(reason):
    w = writer()
    w.feed(Event("text", delta="hello"))
    frames = w.feed(Event("finish", reason=reason))
    assert len(frames) == 2
    assert objects(frames)[0]["choices"][0]["finish_reason"] == reason
    assert frames[-1] == DONE and w.terminal_emitted
    for ev in (Event("finish"), Event("text", delta="late"), Event("error"), Event("keepalive")):
        assert w.feed(ev) == []
    assert w.finish() == []


def test_empty_eof_and_pseudo_do_not_accidentally_enable_done():
    assert list(iter_sse([], CHATGLM_PROFILE, **META))[-1] == DONE
    w = writer(PSEUDO_PROFILE)
    frames = w.finish()
    assert len(frames) == 2
    assert DONE not in frames and not w.terminal_emitted
    assert w.finish() == []


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_usage_placement_empty_choices_and_deduplication(profile):
    w = writer(profile)
    frames = w.feed(Event("text", delta="x"))
    usage_frames = w.feed(Event("usage", usage=USAGE))
    assert bool(usage_frames) is not profile.usage_with_finish
    assert w.feed(Event("usage", usage={"total_tokens": 999})) == []
    frames += usage_frames
    frames += w.feed(Event("finish", reason="stop", usage={"total_tokens": 999}))
    used = [obj for obj in objects(frames) if "usage" in obj]
    assert len(used) == 1 and used[0]["usage"] == USAGE
    if profile.usage_with_finish:
        assert used[0]["choices"][0]["finish_reason"] == "stop"
    elif profile.usage_choices == "empty":
        assert used[0]["choices"] == []
    else:
        assert used[0]["choices"] == [{"index": 0, "delta": {}, "finish_reason": None}]
    assert w.usage_emitted


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_usage_attached_to_finish_is_not_lost(profile):
    frames = writer(profile).feed(Event("finish", reason="length", usage=USAGE))
    used = [obj for obj in objects(frames) if "usage" in obj]
    assert len(used) == 1 and used[0]["usage"] == USAGE
    assert objects(frames)[-1]["choices"][0]["finish_reason"] == "length"


def test_empty_usage_is_a_real_frame_not_a_falsy_missing_value():
    frames = writer(DEEPSEEK_PROFILE).feed(Event("usage", usage={}))
    assert objects(frames)[-1]["usage"] == {}
    assert objects(frames)[-1]["choices"] == []
    assert writer().feed(Event("usage")) == []


def test_deepseek_tool_calls_are_two_frames_and_indices_span_events():
    w = writer(DEEPSEEK_PROFILE)
    w.feed(Event("text", delta="prefix"))
    call = copy.deepcopy(CALL)
    frames = w.feed(Event("native_tool_calls", calls=[call]))
    assert len(frames) == 2
    head, args = [obj["choices"][0]["delta"] for obj in objects(frames)]
    assert head == {"role": "assistant", "tool_calls": [{
        "index": 0, "id": CALL["id"], "type": "function",
        "function": {"name": "lookup", "arguments": ""},
    }]}
    assert args == {"tool_calls": [{"index": 0, "function": {"arguments": CALL["function"]["arguments"]}}]}
    more = w.feed(Event("native_tool_calls", calls=[CALL, {**CALL, "index": 7}]))
    assert len(more) == 4
    assert [o["choices"][0]["delta"]["tool_calls"][0]["index"] for o in objects(more)] == [1, 1, 7, 7]
    assert call == CALL


@pytest.mark.parametrize("profile", [CHATGLM_PROFILE, OPENAI_COMPAT_PROFILE, PSEUDO_PROFILE])
def test_other_profiles_keep_event_tool_grouping(profile):
    w = writer(profile)
    assert w.feed(Event("native_tool_calls")) == []
    frames = w.feed(Event("native_tool_calls", calls=[CALL, CALL]))
    assert len(frames) == 2  # one role frame, one grouped tool frame
    calls = objects(frames)[-1]["choices"][0]["delta"]["tool_calls"]
    assert [call["index"] for call in calls] == [0, 1]
    assert [call["function"] for call in calls] == [CALL["function"], CALL["function"]]


def test_full_chunks_preserve_dynamic_metadata_unknown_fields_and_boundaries():
    w = writer(DEEPSEEK_PROFILE)
    first = chunk({"role": "assistant", "content": ""}, system_fingerprint="fp_12345678")
    second = chunk({"reasoning_content": "想"}, system_fingerprint="")
    second["created"] += 2
    second["choices"][0]["logprobs"] = None
    second["vendor"] = {"a": 1}
    before = copy.deepcopy([first, second])
    actual = w.feed(Event("chunk", frame=first)) + w.feed(Event("chunk", frame=second))
    assert len(actual) == 2  # no synthesized role chunk
    assert objects(actual) == before
    assert [first, second] == before
    assert w.started
    assert w.feed(Event("chunk")) == []


def test_explicit_raw_usage_frames_are_not_rewritten_or_content_deduplicated():
    w = writer(DEEPSEEK_PROFILE)
    frame = chunk(usage=USAGE)
    assert w.feed(Event("chunk", frame=frame)) == w.feed(Event("chunk", frame=frame))
    assert w.usage_emitted
    assert w.feed(Event("usage", usage=USAGE)) == []


def test_keepalive_is_comment_only_unthrottled_and_does_not_start_content():
    w = writer()
    assert w.feed(Event("keepalive")) == [": keepalive\n\n"]
    assert w.feed(Event("keepalive")) == [": keepalive\n\n"]
    assert w.feed(Event("keepalive", delta="one\r\ndata: not-a-frame")) == [": one\n: data: not-a-frame\n\n"]
    assert not w.started and not w.terminal_emitted
    assert len(w.feed(Event("text", delta="x"))) == 2


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
@pytest.mark.parametrize("prefix", [False, True])
def test_inband_error_has_no_done_or_late_frames(profile, prefix):
    w = writer(profile)
    if prefix:
        w.feed(Event("text", delta="hello"))
    frames = w.feed(Event("error", meta={"message": "failed", "type": "upstream_error"}))
    assert objects(frames) == [{"error": {"message": "failed", "type": "upstream_error"}}]
    assert DONE not in frames and not w.terminal_emitted
    assert w.finish() == w.feed(Event("text", delta="late")) == []


def test_error_reason_and_full_error_frame_end_without_a_success_terminal():
    for ev in (
        Event("finish", reason="error", meta={"message": "failed"}),
        Event("chunk", frame={"error": {"message": "failed", "type": "upstream_error"}}),
    ):
        w = writer()
        frames = w.feed(ev)
        assert objects(frames)[0]["error"]["message"] == "failed"
        assert w.finish() == [] and not w.terminal_emitted
    assert objects(writer().finish("error"))[0]["error"]["type"] == "upstream_error"


@pytest.mark.parametrize("prefix", [False, True])
def test_cancellation_adds_zero_frames(prefix):
    w = writer(OPENAI_COMPAT_PROFILE)
    if prefix:
        w.feed(Event("text", delta="hello"))
    w.feed(Event("usage", usage=USAGE))
    assert w.feed(Event("finish", reason="cancelled", usage=USAGE)) == []
    assert w.finish() == [] and not w.terminal_emitted and not w.usage_emitted
    assert writer().finish("cancelled") == []


@pytest.mark.parametrize("exc", [RuntimeError("upstream"), asyncio.CancelledError()])
def test_abnormal_iterator_exit_never_synthesizes_eof_frames(exc):
    def events():
        yield Event("text", delta="prefix")
        raise exc

    gen = iter_sse(events(), CHATGLM_PROFILE, **META)
    frames = [next(gen), next(gen)]
    with pytest.raises(type(exc)):
        next(gen)
    assert DONE not in frames
    assert all(obj["choices"][0]["finish_reason"] is None for obj in objects(frames))


def test_consumer_close_does_not_call_finish(monkeypatch):
    finished = []
    monkeypatch.setattr(SseWriter, "finish", lambda self, *args: finished.append(True) or [DONE])
    gen = iter_sse([Event("text", delta="prefix")], CHATGLM_PROFILE, **META)
    next(gen)
    gen.close()
    assert finished == []


def test_unknown_event_script_only_affects_eof_not_content():
    baseline = list(iter_sse([], CHATGLM_PROFILE, **META))
    assert list(iter_sse([{"type": "future"}, Event("future")], CHATGLM_PROFILE, **META)) == baseline
