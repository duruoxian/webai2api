"""Magpie model naming, legacy request compatibility and canonical routing."""
from __future__ import annotations

import copy
import json

import pytest

from webai2api import models_config as mc
from webai2api.providers import infer_provider, model_capabilities


@pytest.fixture(autouse=True)
def isolated_catalog(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    monkeypatch.setattr(mc, "_cached", None)
    monkeypatch.setattr(mc, "_cached_path", None)
    monkeypatch.setattr(mc, "_cached_sig", ())
    yield path


def test_yuanbao_catalog_exposes_user_names_and_only_real_variants():
    assert mc.provider_models("yuanbao") == ["hy4-flash", "hy4", "ds"]
    assert mc.model_meta("ds")["variants"] == ["low", "high"]
    assert mc.model_meta("hy4-flash")["variants"] == ["low", "high"]
    assert not mc.model_meta("hy4").get("variants")
    for model in ("hy4", "hy4-flash", "ds"):
        assert infer_provider(model) == "yuanbao"
        assert not mc.is_unknown_model(model)
    assert infer_provider("deepseek-v4.1-flash") == "deepseek"


@pytest.mark.parametrize(
    ("old", "target"), [("yb-hunyuan", "hy4-flash"), ("yb-deepseek-v3", "ds")]
)
def test_old_yuanbao_requests_resolve_without_showing_old_names(old, target):
    assert mc.resolve_model(old) == target
    assert mc.provider_for(old) == "yuanbao"
    assert mc.model_entry(old) == mc.model_entry(target)
    assert mc.internal_spec(old) == mc.internal_spec(target)
    assert old not in mc.provider_models("yuanbao")


def test_v2_yuanbao_rename_preserves_user_overrides_and_references(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    cfg["models"] = {
        "yb-hunyuan": {
            "provider": "yuanbao", "display": "Personal name",
            "internal": {"chat_model_id": "user-wire-id", "extension": 7},
            "limits": {"context": 12345, "output": 4567},
            "custom": {"keep": True},
        },
        "yb-deepseek-v3": {"provider": "yuanbao", "internal": {"id": "user-ds"}},
    }
    cfg["aliases"] = {"mine": "yb-deepseek-v3"}
    cfg["platforms"]["yuanbao"]["default_model"] = "yb-hunyuan"
    cfg["fallbacks"] = {"yuanbao": "yb-hunyuan"}
    cfg["quality"] = {"yb-deepseek-v3": {"state": "verified"}}
    cfg["fallback_chains"] = {"yb-hunyuan": ["yb-deepseek-v3"]}
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    before = isolated_catalog.read_bytes()
    normalized = mc.load(force=True)
    assert isolated_catalog.read_bytes() == before
    entry = normalized["models"]["hy4-flash"]
    assert entry["internal"]["chat_model_id"] == "user-wire-id"
    assert entry["internal"]["extension"] == 7
    assert entry["limits"] == {"context": 12345, "output": 4567}
    assert entry["custom"] == {"keep": True}
    assert mc.resolve_model("mine") == "ds"
    assert mc.default_model("yuanbao") == "hy4-flash"
    assert mc.quality("ds")["state"] == "verified"
    assert mc.fallback_chain("hy4-flash") == ["ds"]
    assert mc._normalize(normalized) == normalized


def test_yuanbao_same_provider_collision_preserves_nonconflicting_extensions(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    cfg["models"]["yb-deepseek-v3"] = {
        "provider": "yuanbao", "custom": {"keep": True},
        "internal": {"id": "legacy-id", "extension": 7},
    }
    cfg["models"]["ds"]["internal"]["id"] = "canonical-id"
    cfg["meta"]["yb-deepseek-v3"] = {"custom": {"preserve": True}}
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    loaded = mc.reload()
    assert loaded["models"]["ds"]["custom"] == {"keep": True}
    assert loaded["models"]["ds"]["internal"]["extension"] == 7
    assert mc.internal_spec("ds").id == "canonical-id"
    assert mc.model_meta("ds")["custom"] == {"preserve": True}


def test_yuanbao_collision_with_custom_canonical_id_is_not_rerouted(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    cfg["models"]["ds"]["provider"] = "custom-site"
    cfg["models"]["yb-deepseek-v3"] = {
        "provider": "yuanbao", "internal": {"id": "original-yuanbao"},
    }
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    loaded = mc.reload()
    assert loaded["models"]["yb-deepseek-v3"]["provider"] == "yuanbao"
    assert mc.resolve_model("yb-deepseek-v3") == "yb-deepseek-v3"
    assert mc.provider_for("yb-deepseek-v3") == "yuanbao"
    assert mc.provider_for("ds") == "custom-site"


def test_long_registered_alias_takes_precedence_over_glm_agent_id_shortcut(isolated_catalog):
    from types import SimpleNamespace
    from webai2api.providers import ProviderRegistry

    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    alias = "a" * 24
    cfg["aliases"][alias] = "ds"
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    registry = object.__new__(ProviderRegistry)
    registry.chatglm = object()
    registry.deepseek = object()
    registry.yuanbao = object()
    registry._pools = {"yuanbao": registry.yuanbao}
    registry.store = SimpleNamespace(get_setting=lambda *args: "[]")
    assert registry.pool_for_model(alias) is registry.yuanbao
    assert registry.pool_for_model("b" * 24) is registry.chatglm


def test_history_does_not_readvertise_compatibility_ids(isolated_catalog):
    from types import SimpleNamespace
    from webai2api.providers import ProviderRegistry

    registry = object.__new__(ProviderRegistry)
    registry._pools = {"yuanbao": object(), "deepseek": object()}
    registry.store = SimpleNamespace(
        get_setting=lambda *args: "[]", list_accounts=lambda *args: [],
        list_used_models=lambda **kwargs: [
            {"model": "yb-hunyuan"}, {"model": "yb-deepseek-v3"},
            {"model": "deepseek-chat"}, {"model": "deepseek-unlisted"},
        ],
    )
    ids = {item["id"] for item in registry.model_catalog()}
    assert {"hy4-flash", "hy4", "ds", "deepseek-v4.1-flash"} <= ids
    assert not {"yb-hunyuan", "yb-deepseek-v3", "deepseek-chat", "deepseek-unlisted"} & ids


def test_explicit_canonical_record_wins_and_custom_old_id_is_not_renamed(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    cfg["models"]["ds"]["internal"]["id"] = "canonical-id"
    cfg["models"]["yb-deepseek-v3"] = {"provider": "yuanbao", "internal": {"id": "old-id"}}
    cfg["models"]["yb-hunyuan"] = {"provider": "custom", "internal": {"id": "custom-id"}}
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()
    assert mc.internal_spec("ds").id == "canonical-id"
    assert mc.provider_for("yb-hunyuan") == "custom"
    assert mc.internal_spec("yb-hunyuan").id == "custom-id"


def test_known_pre_mode_yuanbao_mapping_upgrades_without_overwriting_custom_ids(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    for model in ("ds", "hy4-flash"):
        cfg["models"][model]["internal"].pop("modes")
        cfg["models"][model]["internal"].pop("mode_type")
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    assert mc.internal_spec("ds").modes["high"]["chat_model_id"] == "deep_seek"
    assert mc.internal_spec("hy4-flash").modes["high"]["chat_model_id"] == "hunyuan_t1"
    cfg["models"]["ds"]["internal"]["chat_model_id"] = "user-wire"
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    assert mc.internal_spec("ds").modes == {}
    assert mc.internal_spec("ds").chat_model_id == "user-wire"
    cfg["models"]["hy4-flash"]["internal"]["modes"] = {}
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    assert mc.internal_spec("hy4-flash").modes == {}


def test_internal_modes_survive_normalization_without_aliasing_the_config(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    cfg["models"]["ds"]["internal"].update({
        "mode_type": 1,
        "modes": {
            "low": {"chat_model_id": "wire-fast", "mode_type": 1, "support_functions": []},
            "high": {"chat_model_id": "wire-think", "mode_type": 2, "support_functions": []},
        },
    })
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    spec = mc.internal_spec("ds")
    assert spec.mode_type == 1
    assert spec.modes["high"]["chat_model_id"] == "wire-think"
    spec.modes["high"]["chat_model_id"] = "mutated"
    assert mc.internal_spec("ds").modes["high"]["chat_model_id"] == "wire-think"


def test_alias_routes_to_canonical_provider_and_capabilities(isolated_catalog):
    cfg = copy.deepcopy(mc.DEFAULT_CONFIG)
    cfg["aliases"]["my-fast-model"] = "ds"
    isolated_catalog.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()
    assert mc.provider_for("my-fast-model") == "yuanbao"
    assert model_capabilities("my-fast-model") == model_capabilities("ds")


def test_legacy_deepseek_capabilities_remain_request_compatible_but_not_advertised():
    assert model_capabilities("deepseek-chat") == {
        "input": ["image", "text"], "output": ["text"],
        "reasoning": {"supported": False},
    }
    assert model_capabilities("deepseek-reasoner")["reasoning"]["supported"] is True
    assert not mc.is_unknown_model("deepseek-chat")
    assert "deepseek-chat" not in mc.provider_models("deepseek")
    assert mc.resolve_model("deepseek-chat") == "deepseek-chat"


def test_explicit_empty_catalog_does_not_resurrect_compatibility_models(isolated_catalog):
    isolated_catalog.write_text(
        json.dumps({"schema_version": 2, "models": {}, "platforms": {}, "prefixes": []}),
        encoding="utf-8",
    )
    mc.reload()
    assert mc.model_entry("deepseek-chat") == {}
    assert mc.model_entry("yb-hunyuan") == {}
    assert mc.is_unknown_model("deepseek-chat")
