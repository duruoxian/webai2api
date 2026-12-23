"""P2 contracts for the v2 canonical model registry."""
from __future__ import annotations

import json

import pytest

from webai2api import models_config as mc


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    monkeypatch.setattr(mc, "_cached", None)
    monkeypatch.setattr(mc, "_cached_path", None)
    monkeypatch.setattr(mc, "_cached_sig", ())
    monkeypatch.setattr(mc, "_cached_read_only", False)
    yield path


def test_v2_unknown_quality_fallback_keys_round_trip(isolated_registry):
    cfg = mc._normalize({})
    cfg["quality"]["kimi-k3"] = {
        "state": "verified", "reason": "manual", "evidence": "case-1",
        "since": "2026-01-01", "review_by": "2027-01-01", "decided_by": "qa",
        "vendor_extension": {"round_trip": True},
    }
    cfg["fallback_chains"]["kimi-k3"] = ["kimi-k2.8", "kimi-k2.6"]
    cfg["fallback_policy"]["kimi"] = {
        "enabled": True, "max_hops": 2, "vendor_extension": "retained"
    }
    cfg["catalog_extension"] = {"opaque": ["preserve", 7]}

    saved = mc.save(cfg)
    loaded = json.loads(isolated_registry.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == 2
    assert loaded["quality"]["kimi-k3"]["vendor_extension"] == {"round_trip": True}
    assert loaded["fallback_chains"]["kimi-k3"] == ["kimi-k2.8", "kimi-k2.6"]
    assert loaded["fallback_policy"]["kimi"]["vendor_extension"] == "retained"
    assert loaded["catalog_extension"] == {"opaque": ["preserve", 7]}
    assert saved["catalog_extension"] == loaded["catalog_extension"]


def test_v1_migration_is_lossless_and_idempotent():
    v1 = {
        "version": 1,
        "models": {"kimi": ["kimi-custom"]},
        "internal_map": {"kimi-custom": "internal-custom"},
        "aliases": {"latest": "kimi-custom"},
        "fallbacks": {"kimi": "kimi-custom"},
        "prefixes": [["moonshot", "kimi"], ["custom-k", "kimi"]],
        "meta": {"kimi-custom": {"variants": ["fast"], "custom": {"x": 1}}},
        "user_extension": {"preserved": [True, None]},
    }
    migrated = mc.migrate_v1_to_v2(v1)
    assert migrated["schema_version"] == 2
    assert "version" not in migrated
    assert migrated["models"]["kimi-custom"]["provider"] == "kimi"
    assert migrated["models"]["kimi-custom"]["internal"]["id"] == "internal-custom"
    assert migrated["aliases"] == v1["aliases"]
    assert migrated["fallbacks"] == v1["fallbacks"]
    assert migrated["prefixes"] == v1["prefixes"]
    assert migrated["meta"] == v1["meta"]
    assert migrated["user_extension"] == v1["user_extension"]
    assert mc.migrate_v1_to_v2(migrated) == migrated


def _invalid_registry(code: str) -> dict:
    cfg = mc._normalize({})
    if code == "FALLBACK_UNKNOWN":
        cfg["fallback_chains"]["kimi-k3"] = ["kimi-ghost"]
    elif code == "FALLBACK_CROSS_PROVIDER":
        cfg["fallback_chains"]["kimi-k3"] = ["qwen3.7-plus"]
    elif code == "FALLBACK_CYCLE":
        cfg["fallback_chains"]["kimi-k3"] = ["kimi-k2.8"]
        cfg["fallback_chains"]["kimi-k2.8"] = ["kimi-k3"]
    elif code == "FALLBACK_TOO_LONG":
        cfg["fallback_chains"]["kimi-k3"] = [
            "kimi-k2.8", "kimi-k2.6", "kimi-k2.8"
        ]
    elif code == "FALLBACK_TO_DEGRADED":
        cfg["quality"]["kimi-k2.8"] = {"state": "degraded"}
        cfg["fallback_chains"]["kimi-k3"] = ["kimi-k2.8"]
    elif code == "DEFAULT_DEGRADED":
        cfg["quality"]["qwen3.7-plus"] = {"state": "degraded"}
    return cfg


@pytest.mark.parametrize(
    "code",
    [
        "FALLBACK_UNKNOWN", "FALLBACK_CROSS_PROVIDER", "FALLBACK_CYCLE",
        "FALLBACK_TOO_LONG", "FALLBACK_TO_DEGRADED", "DEFAULT_DEGRADED",
    ],
)
def test_save_rejects_six_registry_errors_without_changing_file(isolated_registry, code):
    valid = mc._normalize({})
    mc.save(valid)
    original = isolated_registry.read_bytes()
    invalid = _invalid_registry(code)
    assert code in {item["code"] for item in mc.validate_registry(invalid)}
    with pytest.raises(mc.RegistryValidationError) as raised:
        mc.save(invalid)
    assert code in {item["code"] for item in raised.value.errors}
    assert isolated_registry.read_bytes() == original


def test_disabled_fallback_policy_keeps_chain_as_inert_catalog_data(isolated_registry):
    cfg = mc._normalize({})
    cfg["fallback_policy"]["qwen"] = {"enabled": False, "max_hops": 0}
    saved = mc.save(cfg)
    assert saved["fallback_chains"]["qwen3.8-max"] == ["qwen3.7-plus"]
    assert mc.fallback_policy("qwen") == {"enabled": False, "max_hops": 0}


def test_default_model_skips_degraded_candidates(isolated_registry):
    cfg = mc._normalize({})
    cfg["quality"]["qwen3.7-plus"] = {"state": "degraded"}
    cfg["quality"]["qwen3.8-omni-flash"] = {"state": "degraded"}
    # Load accessors do not write or mutate quality state; this represents an
    # externally edited registry before save-time validation.
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()
    assert mc.default_model("qwen") == ""  # all three platform models are degraded
    cfg["quality"]["qwen3.8-max"] = {"state": "verified"}
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()
    assert mc.default_model("qwen") == "qwen3.8-max"


def test_explicit_user_prefixes_are_append_only_and_auto_prefix_replaces_its_own():
    mc.register_provider("custom", ["custom-a"], prefix="custom-user")
    mc.register_provider("custom", ["custom-b"], prefix="custom-user-v2")
    cfg = mc.load(force=True)
    custom_prefixes = {tuple(pair) for pair in cfg["prefixes"] if pair[1] == "custom"}
    assert {("custom-user", "custom"), ("custom-user-v2", "custom")} <= custom_prefixes

    mc.register_provider("autosite", ["autosite-one"])
    first = mc.load(force=True)["_auto_prefixes"]["autosite"]
    mc.register_provider("autosite", ["autosite-one", "autosite-two"])
    cfg = mc.load(force=True)
    second = cfg["_auto_prefixes"]["autosite"]
    assert second != first
    auto_pairs = {tuple(pair) for pair in cfg["prefixes"] if pair[1] == "autosite"}
    assert (first, "autosite") not in auto_pairs
    assert (second, "autosite") in auto_pairs


def test_unknown_model_predicate_uses_catalog_membership():
    cfg = mc._normalize({})
    cfg["aliases"]["latest-kimi"] = "kimi-k3"
    mc.save(cfg)
    assert mc.is_unknown_model("latest-kimi") is False
    assert mc.is_unknown_model("kimi-new-unlisted") is True
    assert mc.is_unknown_model("") is False


def test_higher_schema_is_read_only(isolated_registry):
    raw = {"schema_version": 3, "future": {"shape": [1, 2]}}
    isolated_registry.write_text(json.dumps(raw), encoding="utf-8")
    loaded = mc.reload()
    assert loaded == raw
    with pytest.raises(mc.UnsupportedSchemaVersionError):
        mc.save({"schema_version": 2, "models": {}})
    assert json.loads(isolated_registry.read_text(encoding="utf-8")) == raw


def test_internal_and_fallback_accessors_keep_types(isolated_registry):
    cfg = mc._normalize({})
    cfg["models"]["kimi-k3"]["internal"].update({
        "id": "k3-upstream", "scenario": "kimi-scenario",
        "chat_model_id": "chat-k3", "model_literal": "model-k3",
        "support_functions": ["search", "web"],
    })
    mc.save(cfg)
    spec = mc.internal_spec("kimi-k3")
    assert spec.id == "k3-upstream"
    assert spec.support_functions == ("search", "web")
    assert mc.fallback_chain("kimi-k3") == ["kimi-k2.8", "kimi-k2.6"]
    assert mc.fallback_policy("kimi") == {"enabled": True, "max_hops": 2}


def test_provider_capabilities_limits_and_catalog_entry_are_config_driven(isolated_registry):
    from webai2api.providers import ProviderRegistry, is_unknown_model, model_capabilities, model_limits

    cfg = mc._normalize({})
    cfg["models"]["deepseek-v4.1-flash"]["capabilities"] = {
        "input": ["text"], "output": ["text"],
        "reasoning": {"supported": False},
    }
    cfg["models"]["deepseek-v4.1-flash"]["limits"] = {
        "context": None, "output": 1234,
    }
    cfg["models"]["deepseek-v4.1-flash"]["limits_source"] = "measured"
    mc.save(cfg)
    assert model_capabilities("deepseek-v4.1-flash") == cfg["models"]["deepseek-v4.1-flash"]["capabilities"]
    assert model_limits("deepseek-v4.1-flash") == {
        "context": 131072, "output": 1234,
        "limit_source": "measured", "limit_unverified": True,
    }
    assert is_unknown_model("deepseek-unlisted-model") is True
    entry = ProviderRegistry._model_entry("qwen3.8-max", "qwen")
    assert entry["quality"]["state"] == "degraded"
    assert entry["fallback"] == ["qwen3.7-plus"]


def _retired_chatglm_catalog() -> dict:
    """A complete user v2 catalog, not a request to seed other providers."""
    old = mc._new_model_entry("chatglm", "GLM-5.3", legacy=True)
    old.update({
        "display": "My GLM", "verified": True,
        "internal": {"id": "old-wire", "scenario": "old-scenario", "selector": "old",
                     "selected_model": "old-selected"},
        "selector": "old-selector", "selected_model": "old-selected",
        "acceptance": {"passed": True},
        "verification": {"evidence": "old-case"},
        "quality": {"state": "verified", "evidence": "old-case"},
        "capabilities": {"input": ["old-modality"]},
        "limits": {"context": 42, "output": 7},
        "custom": {"keep": [1, 2], "acceptance": {"passed": True},
                   "nested": [{"keep": "nested", "selected_model": "old-selected",
                               "verified_at": "2026-01-01", "acceptance_result": "passed",
                               "old_selected_model": "old-selected", "evidence_url": "old-case"}]},
    })
    return {
        "schema_version": 2, "catalog_empty": False,
        "models": {
            "GLM-5.3": old,
            "GLM-5.3-Flash": mc._new_model_entry("chatglm", "GLM-5.3-Flash"),
            "my-other-model": mc._new_model_entry("other-site", "my-other-model"),
        },
        "platforms": {
            "chatglm": {"kind": "web", "prefixes": ["glm"], "default_model": "GLM-5.3"},
            "other-site": {"kind": "custom", "prefixes": [], "default_model": "my-other-model"},
        },
        "prefixes": [["glm", "chatglm"]],
        "fallbacks": {"chatglm": "GLM-5.3", "other-site": "my-other-model"},
        "meta": {
            "GLM-5.3": {
                "variants": ["low"], "tag": "mine", "verified": True,
                "acceptance": {"passed": True}, "selector": "old-selector",
                "custom": {"keep": True, "evidence": "old-case"},
            },
            "my-other-model": {"custom": "untouched"},
        },
        "internal_map": {"GLM-5.3": "old-wire", "my-other-model": "other-wire"},
        "quality": {"GLM-5.3": {"state": "verified"},
                    "my-other-model": {"state": "verified", "evidence": "other-case"}},
        "aliases": {"my-old-request": "GLM-5.3"},
        "fallback_chains": {"GLM-5.3": ["GLM-5.3-Flash"], "GLM-5.3-Flash": ["GLM-5.3"],
                            "my-other-model": []},
        "fallback_policy": {"chatglm": {"enabled": False, "max_hops": 0},
                            "other-site": {"enabled": True, "max_hops": 1}},
        "user_extension": {"keep": [True, None]},
    }


def test_chatglm_defaults_are_54_then_flash_without_changing_global_defaults(monkeypatch):
    from types import SimpleNamespace
    from webai2api import admin_api, providers
    from webai2api.adapters.chatglm import config as glm_config

    expected = ["GLM-5.4", "GLM-5.3-Flash"]
    assert mc.provider_models("chatglm") == expected
    assert providers.PROVIDER_MODELS["chatglm"] == expected
    assert mc.default_model("chatglm") == "GLM-5.4"
    assert mc.DEFAULT_CONFIG["fallbacks"]["chatglm"] == "GLM-5.4"
    assert mc.model_meta("GLM-5.4")["variants"] == ["low", "medium", "high"]
    assert mc.model_entry("GLM-5.4")["verified"] is False
    assert mc.internal_spec("GLM-5.4").id == ""
    assert mc.fallback_policy("chatglm") == {"enabled": False, "max_hops": 0}
    assert mc.fallback_chain("GLM-5.4") == []
    assert providers.DEFAULT_MODEL == "deepseek-v4.1-flash"
    assert mc.default_model("deepseek") == "deepseek-v4.1-flash"
    assert admin_api.STATE_SETTING_DEFAULTS["glm_default_model"] == "GLM-5.4"
    assert admin_api.STATE_SETTING_DEFAULTS["deepseek_default_model"] == "deepseek-chat"
    assert glm_config.GlmConfig().default_model == "GLM-5.4"
    monkeypatch.setattr(glm_config, "_session_store_path", lambda account: "")
    store = SimpleNamespace(get_setting=lambda key, default: default)
    assert glm_config.build_config(store, {}).default_model == "GLM-5.4"
    store.get_setting = lambda key, default: "GLM-5.3" if key == "glm_default_model" else default
    assert glm_config.build_config(store, {}).default_model == "GLM-5.3"  # explicit user setting


def test_chatglm_migration_is_pure_restricted_and_does_not_reuse_model_evidence():
    raw = _retired_chatglm_catalog()
    before = mc._copy(raw)
    migrated = mc.migrate_chatglm_catalog(raw)
    assert raw == before
    assert list(migrated["models"]) == ["GLM-5.4", "GLM-5.3-Flash", "my-other-model"]
    entry = migrated["models"]["GLM-5.4"]
    assert entry["display"] == "My GLM"
    assert entry["custom"] == {"keep": [1, 2], "nested": [{"keep": "nested"}]}
    for key in ("internal", "verified", "capabilities", "limits", "deprecated"):
        assert entry[key] == mc.DEFAULT_CONFIG["models"]["GLM-5.4"][key]
    assert not {"selector", "selected_model", "acceptance", "verification", "quality"} & entry.keys()
    assert migrated["meta"]["GLM-5.4"] == {
        "variants": ["low"], "tag": "mine", "custom": {"keep": True},
    }
    for field in ("meta", "internal_map", "quality"):
        assert "GLM-5.3" not in migrated[field]
    assert "GLM-5.4" not in migrated["internal_map"]
    assert "GLM-5.4" not in migrated["quality"]
    assert migrated["platforms"]["chatglm"]["default_model"] == "GLM-5.4"
    assert migrated["fallbacks"]["chatglm"] == "GLM-5.4"
    assert migrated["aliases"] == raw["aliases"]  # never manufacture request equivalence
    assert migrated["fallback_chains"] == {"GLM-5.3-Flash": [], "my-other-model": []}
    assert migrated["fallback_policy"] == raw["fallback_policy"]
    assert migrated["quality"]["my-other-model"] == raw["quality"]["my-other-model"]
    assert migrated["fallback_chains"]["my-other-model"] == raw["fallback_chains"]["my-other-model"]
    assert migrated["models"]["my-other-model"] == raw["models"]["my-other-model"]
    assert migrated["platforms"]["other-site"] == raw["platforms"]["other-site"]
    assert migrated["meta"]["my-other-model"] == raw["meta"]["my-other-model"]
    assert migrated["prefixes"] == raw["prefixes"]
    assert migrated["user_extension"] == raw["user_extension"]
    assert mc.migrate_chatglm_catalog(migrated) == migrated


def test_chatglm_load_migrates_without_writing_and_save_persists_once(isolated_registry):
    raw = _retired_chatglm_catalog()
    isolated_registry.write_text(json.dumps(raw), encoding="utf-8")
    before = isolated_registry.read_bytes()
    loaded = mc.load(force=True)
    assert "GLM-5.3" not in loaded["models"]
    assert "GLM-5.4" in loaded["models"]
    assert isolated_registry.read_bytes() == before
    saved = mc.save(loaded)
    assert mc.load(force=True) == saved == mc._normalize(saved)
    assert json.loads(isolated_registry.read_text(encoding="utf-8")) == saved


@pytest.mark.parametrize("models", [{}, {"GLM-5.3-Flash": {"provider": "chatglm"}},
                                     {"mine": {"provider": "custom"}}])
def test_chatglm_v2_omission_and_empty_catalog_never_seed_54(models):
    raw = {"schema_version": 2, "models": models, "platforms": {}, "prefixes": [],
           "fallbacks": {"chatglm": "GLM-5.3"}, "internal_map": {"GLM-5.3": "stale"}}
    assert mc.migrate_chatglm_catalog(raw) == raw
    assert set(mc._normalize(raw)["models"]) == set(models)


@pytest.mark.parametrize("changed", [{"catalog_empty": True}, {"schema_version": 3}])
def test_chatglm_migration_respects_explicit_empty_marker_and_future_schema(changed):
    raw = _retired_chatglm_catalog()
    raw.update(changed)
    assert mc.migrate_chatglm_catalog(raw) == raw


@pytest.mark.parametrize("collision", ["source", "target"])
def test_chatglm_migration_does_not_take_over_explicit_custom_ownership(collision):
    raw = _retired_chatglm_catalog()
    model = "GLM-5.3" if collision == "source" else "GLM-5.4"
    raw["models"][model] = {"provider": "my-custom", "internal": {"id": "user-selector"},
                            "verified": True, "acceptance": {"custom": True}}
    assert mc.migrate_chatglm_catalog(raw) == raw
    normalized = mc._normalize(raw)
    assert normalized["models"][model]["provider"] == "my-custom"
    assert normalized["models"][model]["internal"]["id"] == "user-selector"
    assert normalized["models"][model]["acceptance"] == {"custom": True}


def test_chatglm_migration_preserves_existing_54_evidence_and_explicit_defaults():
    raw = _retired_chatglm_catalog()
    target = mc._new_model_entry("chatglm", "GLM-5.4")
    target.update({"display": "New evidence", "verified": True,
                   "internal": {"id": "new-wire", "selected_model": "new-selected"},
                   "selector": "new-selector", "selected_model": "new-selected",
                   "acceptance": {"case": "new-model"},
                   "custom": {"keep": "new", "target": True, "nested": []}})
    raw["models"]["GLM-5.4"] = mc._copy(target)
    raw["meta"]["GLM-5.4"] = {"variants": [], "acceptance": {"case": "new-model"}}
    raw["platforms"]["chatglm"]["default_model"] = "GLM-5.3-Flash"
    raw["fallbacks"]["chatglm"] = "GLM-5.3-Flash"
    migrated = mc.migrate_chatglm_catalog(raw)
    assert migrated["models"]["GLM-5.4"] == target
    assert migrated["meta"]["GLM-5.4"]["variants"] == []
    assert migrated["meta"]["GLM-5.4"]["acceptance"] == {"case": "new-model"}
    assert migrated["meta"]["GLM-5.4"]["tag"] == "mine"
    assert migrated["platforms"]["chatglm"]["default_model"] == "GLM-5.3-Flash"
    assert migrated["fallbacks"]["chatglm"] == "GLM-5.3-Flash"


@pytest.mark.parametrize("old", ["GLM-5.3", "glm-5.3"])
def test_chatglm_legacy_list_migration_replaces_only_the_retired_exact_id(old):
    raw = {"version": 1, "models": {"chatglm": [old, "GLM-5.3-Flash", "GLM-5.3-custom"]},
           "fallbacks": {"chatglm": old}}
    cfg = mc._normalize(raw)
    ids = [mid for mid, entry in cfg["models"].items() if entry["provider"] == "chatglm"]
    assert ids == ["GLM-5.4", "GLM-5.3-Flash", "GLM-5.3-custom"]
    assert cfg["platforms"]["chatglm"]["default_model"] == "GLM-5.4"
    assert cfg["fallbacks"]["chatglm"] == "GLM-5.4"
    assert mc._normalize(cfg) == cfg
    assert not any(entry["provider"] == "chatglm" for entry in
                   mc._normalize({"models": {"chatglm": []}})["models"].values())


@pytest.mark.parametrize("old", ["GLM-5.3", "glm-5.3", "gLm-5.3"])
def test_chatglm_registration_cannot_resurrect_retired_builtin_but_allows_custom(old):
    mc.register_provider("chatglm", [old, "GLM-5.3-Flash", "GLM-5.4", "GLM-5.3-custom"])
    ids = mc.provider_models("chatglm")
    assert not any(mid.lower() == "glm-5.3" for mid in ids)
    assert {"GLM-5.3-Flash", "GLM-5.4", "GLM-5.3-custom"} <= set(ids)
    mc.register_provider("my-custom", [old])
    assert mc.provider_for(old) == "my-custom"
    mc.register_provider("chatglm", [old])
    assert mc.provider_for(old) == "my-custom"
    assert mc.model_entry(old)["provider"] == "my-custom"


def test_chatglm_retired_registration_does_not_replace_deliberate_deletion():
    raw = {"schema_version": 2, "models": {"GLM-5.3-Flash": {"provider": "chatglm"}},
           "platforms": {"chatglm": {"prefixes": ["glm"], "default_model": "GLM-5.3-Flash"}},
           "fallback_chains": {}}
    mc.save(raw)
    mc.register_provider("chatglm", ["GLM-5.3"])
    assert mc.provider_models("chatglm") == ["GLM-5.3-Flash"]
    assert mc.default_model("chatglm") == "GLM-5.3-Flash"


@pytest.mark.parametrize("source", ["usage", "accounts", "probe"])
def test_chatglm_retired_discovery_candidates_are_ignored_at_registration(monkeypatch, source):
    from types import SimpleNamespace
    from webai2api import model_discovery
    from webai2api.providers import ProviderRegistry

    found = ["GLM-5.3", "glm-5.3", "GLM-5.3-custom"]
    store = SimpleNamespace(
        get_setting=lambda *args: "[]",
        list_used_models=lambda **kwargs: [{"model": mid} for mid in found] if source == "usage" else [],
        list_accounts=lambda *args: [{"models": found}] if source == "accounts" else [],
    )
    monkeypatch.setattr(model_discovery, "_store_ref", store)
    monkeypatch.setattr(model_discovery, "_EXTRA_SOURCES", {})
    monkeypatch.setattr(model_discovery, "_TRANSPORT_PROBES", {
        "chatglm": lambda: found if source == "probe" else [],
    })
    monkeypatch.setattr(mc, "_DISCOVERERS", {"chatglm": lambda: model_discovery.discover("chatglm")})
    result = mc.discover_all()
    assert result == {"ok": True, "added": {"chatglm": ["GLM-5.3-custom"]}, "errors": {}}
    assert not any(mid.lower() == "glm-5.3" for mid in mc.load()["models"])
    registry = object.__new__(ProviderRegistry)
    registry.store = store
    registry._pools = {"chatglm": object()}
    assert {item["id"] for item in registry.model_catalog()} == {
        "GLM-5.4", "GLM-5.3-Flash", "GLM-5.3-custom",
    }


def test_chatglm_retired_requests_are_not_silently_upgraded_or_advertised():
    assert mc.resolve_model("GLM-5.3") == "GLM-5.3"
    assert mc.internal_id("GLM-5.3") == "GLM-5.3"
    assert mc.provider_for("GLM-5.3") == "chatglm"  # prefix routing is not model support
    assert mc.model_entry("GLM-5.3") == {}
    assert mc.is_unknown_model("GLM-5.3") is True
    assert "GLM-5.3" not in mc.load()["aliases"]
    assert "GLM-5.3" not in mc.provider_models("chatglm")


@pytest.mark.parametrize("old,new", [("glm-5.3", "GLM-5.4"), ("GLM-5.3", "glm-5.4")])
def test_chatglm_migration_matches_case_without_duplicate_or_custom_takeover(old, new):
    raw = _retired_chatglm_catalog()
    raw["models"][old] = raw["models"].pop("GLM-5.3")
    raw["models"][new] = {"provider": "chatglm", "internal": {"selected_model": "new-selected"}}
    migrated = mc.migrate_chatglm_catalog(raw)
    assert old not in migrated["models"]
    assert [mid for mid in migrated["models"] if mid.lower() == "glm-5.4"] == [new]
    assert migrated["models"][new]["internal"] == {"selected_model": "new-selected"}
    raw["models"][new]["provider"] = "custom"
    assert mc.migrate_chatglm_catalog(raw) == raw


def test_chatglm_explicit_custom_source_request_keeps_ownership_and_evidence(isolated_registry):
    raw = _retired_chatglm_catalog()
    raw["models"]["GLM-5.3"]["provider"] = "custom"
    isolated_registry.write_text(json.dumps(raw), encoding="utf-8")
    assert mc.resolve_model("GLM-5.3") == "GLM-5.3"
    assert mc.provider_for("glm-5.3") == "custom"
    assert mc.model_entry("GLM-5.3")["internal"]["selected_model"] == "old-selected"
    assert mc.is_unknown_model("GLM-5.3") is False
    mc.register_provider("chatglm", ["GLM-5.3"])
    assert mc.provider_for("GLM-5.3") == "custom"
    assert mc.model_entry("GLM-5.3")["verified"] is True


def test_chatglm_removed_builtin_registration_preserves_explicit_empty_catalog(isolated_registry):
    raw = {"schema_version": 2, "catalog_empty": True, "models": {}, "platforms": {},
           "prefixes": [], "fallback_chains": {}, "fallback_policy": {}}
    isolated_registry.write_text(json.dumps(raw), encoding="utf-8")
    before = isolated_registry.read_bytes()
    mc.register_provider("chatglm", ["GLM-5.3", "glm-5.3"])
    assert mc.provider_models("chatglm") == []
    assert mc.load()["platforms"] == {}
    assert mc.load()["prefixes"] == []
    assert isolated_registry.read_bytes() == before
