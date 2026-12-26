"""Unit tests for opt-in pure-data remote catalog rules."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from webai2api import models_config, remote_catalog


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.delenv("WAPI_CATALOG_RULES_URL", raising=False)
    monkeypatch.delenv("WAPI_CATALOG_RULES_ENABLED", raising=False)
    remote_catalog.reset_cache()
    models_config.load(force=True)


@pytest.mark.parametrize("bad_url", [
    "",
    "http://example.com/rules.json",
    "https://user:pass@example.com/rules.json",
    "https://example.com/rules.json#frag",
    "https://example.com/rules.json\n",
])
def test_validate_rules_url_rejects_unsafe_urls(bad_url):
    with pytest.raises(remote_catalog.RemoteRulesError):
        remote_catalog.validate_rules_url(bad_url)


def test_validate_remote_rules_rejects_bad_schema_and_fields():
    with pytest.raises(remote_catalog.RemoteRulesError):
        remote_catalog.validate_remote_rules({"schema_version": 2, "models": {}})
    with pytest.raises(remote_catalog.RemoteRulesError):
        remote_catalog.validate_remote_rules({"schema_version": 1, "models": {}, "exec": "evil"})
    with pytest.raises(remote_catalog.RemoteRulesError):
        remote_catalog.validate_remote_rules({
            "schema_version": 1,
            "models": {"x": {"provider": "unknown"}},
        })
    with pytest.raises(remote_catalog.RemoteRulesError):
        remote_catalog.validate_remote_rules({
            "schema_version": 1,
            "models": {"x": {"provider": "qwen", "limits": {"context": -1}}},
        })


def test_fetch_remote_rules_rejects_oversized_payload():
    big = b" " * (remote_catalog.MAX_RULES_BYTES + 1)
    with pytest.raises(remote_catalog.RemoteRulesError):
        remote_catalog.fetch_remote_rules("https://example.com/rules.json", fetcher=lambda _u: big)


def test_sync_if_enabled_is_noop_when_disabled():
    called = {"n": 0}
    store = SimpleNamespace(get_setting=lambda k, d="": "false" if k == "catalog_rules_enabled" else d)
    res = remote_catalog.sync_if_enabled(store, fetcher=lambda _u: (called.__setitem__("n", 1) or b"{}"))
    assert res == {"applied": False, "reason": "disabled"}
    assert called["n"] == 0


def test_apply_remote_rules_respects_discovered_precedence():
    models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.5", "display": "Live Discovered", "internal": {"selected_model": "glm-5.5-live"},
         "source": "discovered"},
    ])
    doc = {
        "schema_version": 1,
        "updated_at": "2026-12-24",
        "models": {
            "GLM-5.5": {
                "provider": "chatglm",
                "display": "Remote Older",
                "internal": {"selected_model": "glm-5.5-remote"},
            },
            "qwen4-rule": {
                "provider": "qwen",
                "display": "Qwen4 Rule",
                "internal": {"id": "qwen4-rule"},
                "variants": ["low", "medium", "high"],
            },
        },
    }
    raw = json.dumps(doc).encode("utf-8")
    rules = remote_catalog.fetch_remote_rules("https://example.com/rules.json", fetcher=lambda _u: raw)
    res = remote_catalog.apply_remote_rules(rules)
    assert res["applied"] is True
    assert "GLM-5.5" in res["skipped"]["chatglm"]
    assert res["added"]["qwen"] == ["qwen4-rule"]
    assert models_config.model_entry("GLM-5.5")["internal"]["selected_model"] == "glm-5.5-live"
    assert models_config.model_entry("qwen4-rule")["discovery"]["source"] == "remote_rule"


@pytest.mark.parametrize("omitted", ["GLM-5.3-Flash", "glm-5.3-flash"])
def test_remote_rules_preserve_omitted_builtins_and_merge_other_models(omitted):
    cfg = models_config.default_catalog()
    del cfg["models"]["GLM-5.3-Flash"]
    models_config.save(cfg)
    rules = {
        "schema_version": 1,
        "models": {
            omitted: {"provider": "chatglm"},
            "glm-5.4": {"provider": "chatglm", "internal": {"id": "updated"}},
            "glm-new-rule": {"provider": "chatglm"},
        },
    }
    result = remote_catalog.apply_remote_rules(rules)
    assert result["skipped"] == {"chatglm": [omitted]}
    assert result["updated"] == {"chatglm": ["GLM-5.4"]}
    assert result["added"] == {"chatglm": ["glm-new-rule"]}
    models_config.reload()
    assert models_config.provider_models("chatglm") == ["GLM-5.4", "glm-new-rule"]
    assert models_config.internal_id("GLM-5.4") == "updated"

    # Explicit discovery retains its own insertion policy.
    discovered = models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.3-Flash", "source": "discovered"},
    ])
    assert discovered["added"] == ["GLM-5.3-Flash"]


def test_remote_rules_leave_explicitly_empty_catalog_empty():
    models_config.save({"schema_version": 2, "models": {}, "fallback_chains": {}})
    result = remote_catalog.apply_remote_rules({
        "schema_version": 1,
        "models": {"GLM-5.4": {"provider": "chatglm"}, "glm-new-rule": {"provider": "chatglm"}},
    })
    assert result["skipped"] == {"chatglm": ["GLM-5.4", "glm-new-rule"]}
    assert models_config.reload()["models"] == {}


def test_repo_catalog_rules_json_is_valid():
    from pathlib import Path

    rules_path = Path(__file__).resolve().parents[1] / "catalog" / "rules.json"
    doc = json.loads(rules_path.read_text(encoding="utf-8"))
    validated = remote_catalog.validate_remote_rules(doc)
    providers = {entry["provider"] for entry in validated["models"].values()}
    assert providers == {"deepseek", "chatglm", "kimi", "qwen", "yuanbao"}


def test_default_urls_mirror_fallback_and_opt_out(monkeypatch):
    seen: list[str] = []
    payload = json.dumps({
        "schema_version": 1,
        "updated_at": "2026-12-24",
        "models": {"GLM-6.0": {"provider": "chatglm", "internal": {"selected_model": "glm-6.0"}}},
    }).encode("utf-8")

    def fake_fetch(url: str) -> bytes:
        seen.append(url)
        if "raw.githubusercontent.com" in url:
            raise OSError("timeout")
        return payload

    res = remote_catalog.sync_if_enabled(None, fetcher=fake_fetch, use_default=True)
    assert res["applied"] is True
    assert res["added"]["chatglm"] == ["GLM-6.0"]
    assert "cdn.jsdelivr.net" in res["url"]
    assert len(seen) == 2

    monkeypatch.setenv("WAPI_CATALOG_RULES_ENABLED", "0")
    res_off = remote_catalog.sync_if_enabled(None, fetcher=fake_fetch, use_default=True)
    assert res_off == {"applied": False, "reason": "disabled"}


def test_sync_if_enabled_ttl_and_force_bypass(monkeypatch):
    now = [1000.0]
    calls = {"n": 0}
    monkeypatch.setenv("WAPI_CATALOG_RULES_URL", "https://example.com/rules.json")

    def fake_fetch(_url: str) -> bytes:
        calls["n"] += 1
        return json.dumps({
            "schema_version": 1,
            "models": {"kimi-k4": {"provider": "kimi", "internal": {"id": "k4"}}},
        }).encode("utf-8")

    r1 = remote_catalog.sync_if_enabled(None, fetcher=fake_fetch, ttl_s=3600, clock=lambda: now[0])
    assert r1["applied"] is True and calls["n"] == 1

    now[0] += 60
    r2 = remote_catalog.sync_if_enabled(None, fetcher=fake_fetch, ttl_s=3600, clock=lambda: now[0])
    assert r2 == {"applied": False, "reason": "cached"} and calls["n"] == 1

    r3 = remote_catalog.sync_if_enabled(None, fetcher=fake_fetch, force=True, ttl_s=3600, clock=lambda: now[0])
    assert r3["applied"] is True and calls["n"] == 2
