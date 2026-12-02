from __future__ import annotations

from webai2api import models_config
from webai2api.gateway import normalize_reasoning
from webai2api.providers import ProviderRegistry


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


def test_model_meta_glm_variants():
    assert models_config.model_meta("GLM-5.3")["variants"] == [
        "low",
        "medium",
        "high",
    ]


def test_model_meta_unknown_empty():
    assert models_config.model_meta("no-such-model") == {}


def test_model_entry_includes_variants():
    entry = ProviderRegistry._model_entry("GLM-5.3", "chatglm")
    assert entry["variants"] == ["low", "medium", "high"]
