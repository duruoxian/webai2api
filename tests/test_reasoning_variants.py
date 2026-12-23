from __future__ import annotations

import pytest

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


@pytest.mark.parametrize("model", ["GLM-5.4", "GLM-5.3-Flash"])
def test_model_meta_glm_variants(model, tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    assert models_config.model_meta(model)["variants"] == [
        "low",
        "medium",
        "high",
    ]


def test_model_meta_unknown_empty():
    assert models_config.model_meta("no-such-model") == {}


@pytest.mark.parametrize("model", ["GLM-5.4", "GLM-5.3-Flash"])
def test_model_entry_includes_variants(model, tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    entry = ProviderRegistry._model_entry(model, "chatglm")
    assert entry["variants"] == ["low", "medium", "high"]
