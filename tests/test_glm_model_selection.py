"""GLM website selector wiring, trusted defaults and restricted catalog upgrades."""
from __future__ import annotations

from copy import deepcopy
import json
import logging

import pytest

from webai2api import models_config
from webai2api.adapters.chatglm.client import ChatGlmWebClient, GlmError
from webai2api.adapters.chatglm.config import GlmConfig


@pytest.fixture
def client():
    return ChatGlmWebClient(GlmConfig(), logging.getLogger("test.glm.selection"))


@pytest.fixture
def records(monkeypatch):
    values = {
        "GLM-5.4": {
            "provider": "chatglm",
            "internal": {"selected_model": "fixture-web-selector-54"},
        },
        "GLM-5.3-Flash": {
            "provider": "chatglm",
            "internal": {"selected_model": "fixture-web-selector-53-flash"},
        },
    }
    monkeypatch.setattr(models_config, "model_entry", lambda model: deepcopy(values.get(model, {})))
    return values


@pytest.mark.parametrize("model,selector", [
    ("GLM-5.4", "fixture-web-selector-54"),
    ("GLM-5.3-Flash", "fixture-web-selector-53-flash"),
])
def test_explicit_website_selector_is_model_specific(client, records, model, selector):
    before = deepcopy(records)
    body = client._body("hello", model, conv_id="fixture-conversation")
    assert body["meta_data"]["selected_model"] == selector
    assert body["assistant_id"] == client.config.assistant_id
    assert body["conversation_id"] == "fixture-conversation"
    assert records == before


@pytest.mark.parametrize("internal", [
    {},
    {"selected_model": ""},
    {"selected_model": None},
    {"id": "fixture-old-internal", "chat_model_id": "fixture-api-model"},
])
def test_missing_selector_is_not_guessed_from_name_or_other_ids(client, records, internal):
    records["GLM-5.4"]["internal"] = internal
    assert "selected_model" not in client._body("hello", "GLM-5.4")["meta_data"]
    assert "selected_model" not in client._body("hello", "GLM-5.3")["meta_data"]


def test_explicit_custom_ownership_does_not_supply_chatglm_selector(client, records):
    records["GLM-5.4"]["provider"] = "custom"
    assert "selected_model" not in client._body("hello", "GLM-5.4")["meta_data"]


@pytest.mark.parametrize("selector", [False, 5.4, 0, [], {}, {"selected_model": "nested"}, "   "])
def test_invalid_explicit_selector_fails_instead_of_silently_ignoring_it(client, records, selector):
    records["GLM-5.4"]["internal"]["selected_model"] = selector
    with pytest.raises(GlmError, match="selected_model") as exc:
        client._body("hello", "GLM-5.4")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("effort,mode,mapped_effort", [
    ("low", None, None),
    ("medium", "zero", "high"),
    ("high", "zero", "high"),
    ("max", "zero", "max"),
])
def test_selector_does_not_change_existing_reasoning_mapping(client, records, effort, mode, mapped_effort):
    meta = client._body("hello", "GLM-5.4", effort=effort)["meta_data"]
    assert meta["selected_model"] == "fixture-web-selector-54"
    assert meta["chat_mode"] == mode
    assert meta.get("reasoning_effort") == mapped_effort


def test_selector_preserves_opaque_value_and_image_parts(client, records):
    records["GLM-5.4"]["internal"]["selected_model"] = " fixture-opaque-selector "
    images = [{"file_id": "fixture-image", "image_url": "https://example.invalid/image.png"}]
    body = client._body("hello", "GLM-5.4", image_items=images)
    assert body["meta_data"]["selected_model"] == " fixture-opaque-selector "
    assert body["meta_data"]["input_question_type"] == "image_upload"
    assert body["messages"][0]["content"][1] == {"type": "image", "image": images}


def test_real_v2_registry_selector_reaches_request_body(client, monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(models_config, "config_path", lambda: path)
    monkeypatch.setattr(models_config, "_cached", None)
    monkeypatch.setattr(models_config, "_cached_path", None)
    monkeypatch.setattr(models_config, "_cached_sig", ())
    monkeypatch.setattr(models_config, "_cached_read_only", False)
    catalog = models_config.default_catalog()
    catalog["models"]["GLM-5.4"] = {
        "provider": "chatglm",
        "internal": {"selected_model": "fixture-persisted-54"},
    }
    catalog["models"]["GLM-5.3-Flash"]["internal"]["selected_model"] = "fixture-persisted-flash"
    models_config.save(catalog)
    assert client._body("hello", "GLM-5.4")["meta_data"]["selected_model"] == "fixture-persisted-54"
    assert client._body("hello", "GLM-5.3-Flash")["meta_data"]["selected_model"] == "fixture-persisted-flash"


_WEBSITE_SELECTORS = [
    ("GLM-5.4", "glm-5.4"),
    ("GLM-5.3-Flash", "glm-5.3-flash"),
]


@pytest.fixture
def registry_path(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(models_config, "config_path", lambda: path)
    monkeypatch.setattr(models_config, "_cached", None)
    monkeypatch.setattr(models_config, "_cached_path", None)
    monkeypatch.setattr(models_config, "_cached_sig", ())
    monkeypatch.setattr(models_config, "_cached_read_only", False)
    return path


def _selection_catalog(models, **updates):
    return {
        "schema_version": 2, "models": deepcopy(models), "platforms": {},
        "prefixes": [], "fallbacks": {}, "quality": {},
        "fallback_chains": {}, "fallback_policy": {}, **updates,
    }


@pytest.mark.parametrize("model,selector", _WEBSITE_SELECTORS)
def test_builtin_defaults_use_observed_website_selectors_without_verification(
    client, registry_path, model, selector,
):
    for catalog in (models_config.DEFAULT_CONFIG, models_config.default_catalog(), models_config.load(force=True)):
        entry = catalog["models"][model]
        assert entry["internal"]["selected_model"] == selector
        assert entry["verified"] is False
        assert "quality" not in entry
        assert model not in catalog["quality"]
    assert client._body("hello", model)["meta_data"]["selected_model"] == selector
    assert not registry_path.exists()  # loading never writes the user's catalog


@pytest.mark.parametrize("model,selector", _WEBSITE_SELECTORS)
@pytest.mark.parametrize("internal", [None, {}, {"selected_model": ""}, {"selected_model": None}])
def test_load_fills_only_missing_builtin_selector_without_writing(
    client, registry_path, model, selector, internal,
):
    entry = {"provider": "chatglm", "custom": {"keep": True}}
    if internal is not None:
        entry["internal"] = {"id": "fixture-unrelated-id", **internal}
    raw = _selection_catalog({model: entry})
    registry_path.write_text(json.dumps(raw), encoding="utf-8")
    before = registry_path.read_bytes()
    loaded = models_config.load(force=True)
    result = loaded["models"][model]
    assert result["internal"]["selected_model"] == selector
    assert result["custom"] == {"keep": True}
    if internal is not None:
        assert result["internal"]["id"] == "fixture-unrelated-id"
    assert result["verified"] is False
    assert loaded["quality"] == {}
    assert set(loaded["models"]) == {model}
    assert client._body("hello", model)["meta_data"]["selected_model"] == selector
    assert registry_path.read_bytes() == before
    saved = models_config.save(loaded)
    assert models_config.load(force=True) == saved == models_config._normalize(saved)
    assert json.loads(registry_path.read_text(encoding="utf-8")) == saved


@pytest.mark.parametrize("model,default_selector", _WEBSITE_SELECTORS)
@pytest.mark.parametrize("selector", ["fixture-custom-selector", " opaque selector ", "   ", False, 0, [], {}])
def test_normalization_preserves_every_explicit_nonempty_selector(model, default_selector, selector):
    entry = {
        "provider": "chatglm", "internal": {"selected_model": selector},
        "verified": True, "quality": {"state": "verified", "evidence": "user-case"},
    }
    raw = _selection_catalog({model: entry})
    before = deepcopy(raw)
    result = models_config._normalize(raw)["models"][model]
    assert result["internal"]["selected_model"] == selector
    assert type(result["internal"]["selected_model"]) is type(selector)
    assert result["verified"] is True
    assert result["quality"] == entry["quality"]
    assert raw == before


@pytest.mark.parametrize("models", [
    {},
    {"GLM-5.4": {"provider": "chatglm"}},
    {"GLM-5.3-Flash": {"provider": "chatglm"}},
    {"mine": {"provider": "custom"}},
])
@pytest.mark.parametrize("empty_marker", [False, True])
def test_selector_upgrade_never_seeds_deleted_models_or_empty_v2_catalog(models, empty_marker):
    raw = _selection_catalog(models, catalog_empty=empty_marker)
    before = deepcopy(raw)
    normalized = models_config._normalize(raw)
    assert set(normalized["models"]) == set(models)
    assert normalized["platforms"] == {}
    assert raw == before


@pytest.mark.parametrize("model,selector", _WEBSITE_SELECTORS)
@pytest.mark.parametrize("ownership", [
    {"provider": "custom"},
    {"provider": "chatglm", "owned_by": "custom"},
    {},  # a name/prefix alone is not explicit built-in ownership
])
@pytest.mark.parametrize("internal", [{}, {"selected_model": ""}, {"selected_model": "fixture-user-owned"}])
def test_selector_upgrade_respects_same_named_custom_ownership(model, selector, ownership, internal):
    raw = _selection_catalog({model: {**ownership, "internal": internal, "verified": True}})
    normalized = models_config._normalize(raw)
    entry = normalized["models"][model]
    assert entry["internal"].get("selected_model") == internal.get("selected_model")
    assert entry["verified"] is True
    if "provider" in ownership:
        assert entry["provider"] == ownership["provider"]


def test_selector_upgrade_does_not_guess_other_glm_ids_or_future_schema():
    raw = _selection_catalog({
        "GLM-5.3-custom": {"provider": "chatglm"},
        "GLM-5.4-custom": {"provider": "chatglm"},
    })
    normalized = models_config._normalize(raw)
    assert set(normalized["models"]) == set(raw["models"])
    assert all("selected_model" not in entry["internal"] for entry in normalized["models"].values())
    future = _selection_catalog({"GLM-5.4": {"provider": "chatglm"}}, schema_version=3)
    assert models_config._normalize(future) == future


def test_retired_selector_and_verified_evidence_are_not_inherited_by_new_default():
    raw = _selection_catalog({
        "GLM-5.3": {
            "provider": "chatglm", "verified": True,
            "internal": {"selected_model": "fixture-retired-selector"},
            "quality": {"state": "verified", "evidence": "fixture-retired-case"},
        },
        "GLM-5.3-Flash": {"provider": "chatglm"},
    }, quality={"GLM-5.3": {"state": "verified", "evidence": "fixture-retired-case"}})
    before = deepcopy(raw)
    normalized = models_config._normalize(raw)
    assert set(normalized["models"]) == {"GLM-5.4", "GLM-5.3-Flash"}
    for model, selector in _WEBSITE_SELECTORS:
        entry = normalized["models"][model]
        assert entry["internal"]["selected_model"] == selector
        assert entry["verified"] is False
        assert "quality" not in entry
    assert normalized["quality"] == {}
    assert models_config._normalize(normalized) == normalized
    assert raw == before
