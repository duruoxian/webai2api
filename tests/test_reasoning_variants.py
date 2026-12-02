from __future__ import annotations

from webai2api.gateway import normalize_reasoning


def test_maps_ai_sdk_reasoning_effort():
    payload = {"reasoning": {"effort": "high"}}
    normalize_reasoning(payload)
    assert payload["reasoning_effort"] == "high"


def test_explicit_reasoning_effort_wins():
    payload = {"reasoning_effort": "low", "reasoning": {"effort": "high"}}
    normalize_reasoning(payload)
    assert payload["reasoning_effort"] == "low"


def test_noop_without_reasoning():
    payload = {"messages": []}
    normalize_reasoning(payload)
    assert "reasoning_effort" not in payload
