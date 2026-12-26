"""Frozen per-frame bytes plus offline comparisons with the provider clients.

Fixtures are source-authored offline captures, not recordings of real sites.
Legacy comparisons freeze time/uuid, replace event sources and usage functions,
and never construct a network connection or authenticate an account.
"""
from __future__ import annotations

import copy
import importlib
import json
import logging
import time
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from webai2api.adapters.wire import (
    DEEPSEEK_PROFILE,
    PROFILES,
    SseWriter,
    WireProfile,
    WireProfileMismatch,
    iter_sse,
    selfcheck,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wire"
PROVIDERS = ("deepseek", "chatglm", "kimi", "qwen")
LEGACY_CASES = ("text_finish", "tool_calls", "usage")
CREATED = 1700000000
FIXED_UUID = uuid.UUID("0123456789abcdef0123456789abcdef")
COMPLETION_ID = "chatcmpl-0123456789abcdef01234567"
MODEL = "wire-model"
USAGE = {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}
CALL = {
    "id": "call-wire-0", "type": "function",
    "function": {"name": "lookup", "arguments": '{"city":"杭州"}'},
}


def _load_fixtures():
    records = []
    for path in sorted(FIXTURES.glob("*/*.ndjson")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                records.append((path, number, json.loads(line)))
    return records


WIRE_CASES = _load_fixtures()
CASE_IDS = [f"{path.parent.name}/{path.stem}:{number}" for path, number, _ in WIRE_CASES]


def legacy_frames(provider, case, monkeypatch):
    """Capture provider SSE frames using only synthetic in-memory upstream data."""
    monkeypatch.setattr(time, "time", lambda: CREATED)
    monkeypatch.setattr(uuid, "uuid4", lambda: FIXED_UUID)
    if provider == "deepseek":
        module = importlib.import_module("webai2api.adapters.deepseek.services.deepseek_client")
        translator = importlib.import_module("webai2api.adapters.deepseek.services.translator")
        tools = importlib.import_module("webai2api.adapters.deepseek.services.tool_calling")
        monkeypatch.setattr(translator, "system_fingerprint", lambda model: "fp_wire0001")
        role = translator._build_chunk(MODEL, {"role": "assistant", "content": ""}, completion_id=COMPLETION_ID)
        frames = [module._sse(role)]
        if case == "text_finish":
            frames.append(module._make_content_chunk("你好", MODEL, COMPLETION_ID))
        elif case == "tool_calls":
            call = tools.ParsedToolCall(CALL["id"], CALL["function"]["name"], CALL["function"]["arguments"])
            frames.extend(module._make_tool_call_chunks([call], MODEL, COMPLETION_ID))
        usage = {
            "id": COMPLETION_ID, "object": "chat.completion.chunk", "created": CREATED,
            "model": MODEL, "system_fingerprint": "", "choices": [], "usage": USAGE,
        }
        frames.append(module._sse(usage))
        reason = "tool_calls" if case == "tool_calls" else "length" if case == "usage" else "stop"
        frames.append(module._make_finish_chunk(reason, MODEL, COMPLETION_ID))
        frames.append("data: [DONE]\n\n")
        return frames

    module = importlib.import_module(f"webai2api.adapters.{provider}.client")
    cls = getattr(module, {"chatglm": "ChatGlmWebClient", "kimi": "KimiWebClient", "qwen": "QwenWebClient"}[provider])
    client = cls.__new__(cls)
    client.config = SimpleNamespace(
        default_model=MODEL, legacy_reasoning_in_content=False,
        session_cache_enabled=False, delete_conversation=False,
    )
    client.logger = logging.getLogger("test.wire.offline")
    client._conv_cache = SimpleNamespace(delete_by_session_id=lambda _: None)
    text = "你好" if case == "text_finish" else ""
    if provider == "kimi" and case == "usage":
        # A truncated answer requires at least one visible character. Empty
        # streams now have an explicit error terminal, covered separately.
        text = "好"
    upstream = {
        "text": text, "reasoning": "", "__done__": True,
        "finish_seen": case not in ("usage", "empty_cut"), "tool_calls": [copy.deepcopy(CALL)] if case == "tool_calls" else [],
    }
    client._stream_events = lambda payload: iter([copy.deepcopy(upstream)])
    monkeypatch.setattr(module, "_usage", lambda *args, **kwargs: dict(USAGE))
    payload = {"model": MODEL, "messages": [{"role": "user", "content": "synthetic"}]}
    if case == "tool_calls":
        monkeypatch.setattr(module, "_parse_tool_calls", lambda *args, **kwargs: [copy.deepcopy(CALL)])
        payload.update({
            "tools": [{"type": "function", "function": {
                "name": "lookup", "parameters": {"type": "object", "properties": {}},
            }}],
            "tool_choice": "required",
        })
    return list(client.stream_chat_completion(payload))


def test_fixture_inventory_has_four_providers_times_three_cases():
    inventory = {(case["profile"], case["case"]) for _, _, case in WIRE_CASES}
    assert {(p, c) for p in PROVIDERS for c in LEGACY_CASES} <= inventory
    assert len(WIRE_CASES) >= 12


@pytest.mark.parametrize("path,number,case", WIRE_CASES, ids=CASE_IDS)
def test_fixture_each_frame_matches_utf8_bytes(path, number, case):
    assert case["profile"] == path.parent.name
    assert case["case"] == path.stem
    assert case["source"]["mode"] == "offline-source-capture"
    assert case["events"] and case["expected_frames"]
    frames = iter_sse(case["events"], PROFILES[case["profile"]], **case["writer"])
    # Compare while iterating, not by concatenating frames (which hides drift).
    for index, expected in enumerate(case["expected_frames"]):
        actual = next(frames, None)
        assert actual is not None, f"{path}:{number} missing frame {index}"
        assert actual.encode("utf-8") == expected.encode("utf-8"), f"{path}:{number} frame {index}"
        assert actual.endswith("\n\n") and "\r" not in actual
    assert next(frames, None) is None, f"{path}:{number} unexpected extra frame"


@pytest.mark.parametrize(
    "path,number,case",
    [entry for entry in WIRE_CASES if entry[2]["case"] in LEGACY_CASES],
    ids=[name for name, entry in zip(CASE_IDS, WIRE_CASES) if entry[2]["case"] in LEGACY_CASES],
)
def test_fixture_matches_provider_encoder(path, number, case, monkeypatch):
    actual = legacy_frames(case["profile"], case["case"], monkeypatch)
    assert len(actual) == len(case["expected_frames"]), f"{path}:{number} frame count"
    for index, (frame, expected) in enumerate(zip(actual, case["expected_frames"])):
        assert frame.encode("utf-8") == expected.encode("utf-8"), f"{path}:{number} legacy frame {index}"


@pytest.mark.parametrize("case", ["empty_cut", "empty_finished"])
def test_kimi_empty_stream_has_error_in_place_of_success(case, monkeypatch):
    frames = legacy_frames("kimi", case, monkeypatch)
    # Freeze the same role, usage and DONE bytes for both kinds of empty reply.
    usage = next(c["expected_frames"] for _, _, c in WIRE_CASES
                 if c["profile"] == "kimi" and c["case"] == "usage")
    assert frames == [usage[0], usage[-3],
                      'data: {"error": {"type": "upstream_error", "reason": "empty_response", '
                      '"message": "Kimi 未返回正文或有效工具调用。请先核对已执行的操作，避免重复执行。"}}\n\n',
                      "data: [DONE]\n\n"]


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES)
def test_selfcheck_all_builtin_profiles(profile):
    assert selfcheck(profile) is None


@pytest.mark.parametrize("change", [
    {"separators": (",", ":")},
    {"ensure_ascii": True},
    {"chunk_extra": {"fingerprint": "changed"}},
    {"choice_extra": {"logprobs": None}},
    {"usage_choices": "empty"},
    {"usage_with_finish": True},
    {"emit_done": False},
])
def test_selfcheck_rejects_profile_byte_drift(change):
    with pytest.raises(WireProfileMismatch, match="chatglm:"):
        selfcheck(replace(PROFILES["chatglm"], **change))


def test_selfcheck_rejects_unregistered_profile():
    with pytest.raises(WireProfileMismatch, match="unknown wire profile"):
        selfcheck(WireProfile(name="not-registered"))


def test_profile_flags_match_the_existing_sse_shapes():
    assert set(PROFILES) == {"deepseek", "chatglm", "kimi", "qwen", "openai_compat", "pseudo"}
    assert DEEPSEEK_PROFILE.separators == (",", ":")
    assert DEEPSEEK_PROFILE.usage_choices == "empty"
    assert DEEPSEEK_PROFILE.chunk_extra == {"system_fingerprint": ""}
    assert DEEPSEEK_PROFILE.choice_extra == {"logprobs": None}
    for name, profile in PROFILES.items():
        assert profile.ensure_ascii is False
        assert profile.usage_with_finish is (name in {"openai_compat", "pseudo"})
        assert profile.emit_done is (name != "pseudo")
        if name != "deepseek":
            assert profile.separators is None


def test_generated_ids_and_timestamps_can_be_frozen_or_injected(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: CREATED)
    monkeypatch.setattr(uuid, "uuid4", lambda: FIXED_UUID)
    generated = SseWriter(PROFILES["chatglm"], model=MODEL)
    assert generated.completion_id == COMPLETION_ID and generated.created == CREATED
    injected = SseWriter(PROFILES["chatglm"], completion_id="fixed-id", created=0)
    assert injected.completion_id == "fixed-id" and injected.created == 0


@pytest.mark.parametrize("name", ["openai_compat", "pseudo"])
def test_combined_usage_profiles_have_independent_literal_frames(name):
    frames = list(iter_sse([
        {"type": "text", "delta": "你好"},
        {"type": "usage", "usage": USAGE},
        {"type": "finish", "reason": "tool_calls"},
    ], PROFILES[name], model="m", completion_id="i", created=1))
    expected = (
        'data: {"id": "i", "object": "chat.completion.chunk", "created": 1, "model": "m", '
        '"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], '
        '"usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}}\n\n'
    )
    assert len(frames) == 3 + int(PROFILES[name].emit_done)
    assert frames[2].encode("utf-8") == expected.encode("utf-8")
    assert frames.count("data: [DONE]\n\n") == int(PROFILES[name].emit_done)
