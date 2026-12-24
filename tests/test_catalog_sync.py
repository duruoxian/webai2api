"""Unit tests for structured upstream model discovery and safe catalog sync."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from webai2api import catalog_sync, models_config, qwen_relay
from webai2api.adapters.kimi import client as kimi_client
from webai2api.adapters.yuanbao.config import YuanbaoWebConfig
from webai2api.adapters.yuanbao.web_client import YuanbaoWebClient
from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store


@pytest.fixture(autouse=True)
def _isolate_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    models_config.load(force=True)
    catalog_sync.default_manager().reset()
    yield
    catalog_sync.default_manager().reset()


# ── Pure parser tests for all 5 platforms ────────────────────────────────────
def test_parse_yuanbao_catalog_maps_builtins_and_new_family():
    raw = {
        "models": [
            {
                "id": "hunyuan",
                "name": "混元",
                "modes": [
                    {"chat_model_id": "hunyuan_gpt_175B_0404", "mode_type": 1, "support_functions": []},
                    {"chat_model_id": "hunyuan_t1", "mode_type": 2, "support_functions": []},
                ],
            },
            {
                "id": "hunyuan_x",
                "name": "混元 X",
                "modes": [
                    {"chat_model_id": "hunyuan_x_fast", "mode_type": 1, "support_functions": ["search"]},
                    {"chat_model_id": "hunyuan_x_think", "mode_type": 2, "support_functions": []},
                    {"chat_model_id": "hunyuan_x_disabled", "mode_type": 1, "disable": True},
                ],
            },
        ]
    }
    parsed = catalog_sync.parse_yuanbao_catalog(raw)
    by_id = {m.id: m for m in parsed}
    assert "hy4-flash" in by_id
    assert by_id["hy4-flash"].variants == ("low", "high")
    assert by_id["hy4-flash"].internal["modes"]["low"]["chat_model_id"] == "hunyuan_gpt_175B_0404"
    assert by_id["hy4-flash"].internal["modes"]["high"]["chat_model_id"] == "hunyuan_t1"
    assert "yb-hunyuan_x" in by_id
    new_m = by_id["yb-hunyuan_x"]
    assert new_m.display == "混元 X"
    assert new_m.variants == ("low", "high")
    assert new_m.internal["modes"]["low"]["chat_model_id"] == "hunyuan_x_fast"
    assert new_m.internal["modes"]["low"]["support_functions"] == ["search"]
    assert new_m.internal["modes"]["high"]["chat_model_id"] == "hunyuan_x_think"


def test_parse_qwen_models_extracts_caps_and_limits():
    raw = {
        "data": [
            {
                "id": "qwen4-max",
                "name": "Qwen4 Max",
                "info": {
                    "meta": {
                        "capabilities": {"vision": True, "thinking": True},
                        "max_context_length": 524288,
                        "max_output_tokens": 65536,
                    }
                },
            },
            {
                "id": "qwen4-fast",
                "name": "Qwen4 Fast",
                "info": {"meta": {"capabilities": {"thinking": False}}},
            },
        ]
    }
    parsed = {m.id: m for m in catalog_sync.parse_qwen_models(raw)}
    assert parsed["qwen4-max"].display == "Qwen4 Max"
    assert parsed["qwen4-max"].internal == {"id": "qwen4-max"}
    assert parsed["qwen4-max"].capabilities["input"] == ["image", "text"]
    assert parsed["qwen4-max"].limits == {"context": 524288, "output": 65536}
    assert parsed["qwen4-max"].variants == ("low", "medium", "high")
    assert parsed["qwen4-fast"].capabilities["reasoning"] == {"supported": False}
    assert parsed["qwen4-fast"].variants == ()


def test_parse_chatglm_models_filters_retired_glm_5_3():
    raw = {
        "models": [
            {"id": "GLM-5.3", "selected_model": "glm-5.3", "name": "GLM-5.3"},
            {"id": "GLM-5.5", "selected_model": "glm-5.5", "name": "GLM-5.5"},
            {"id": "GLM-5.4", "selected_model": "glm-5.4", "name": "GLM-5.4"},
        ]
    }
    parsed = catalog_sync.parse_chatglm_models(raw)
    ids = [m.id for m in parsed]
    assert "GLM-5.3" not in ids
    assert ids == ["GLM-5.5", "GLM-5.4"]
    assert parsed[0].internal == {"selected_model": "glm-5.5"}


def test_parse_kimi_models_assigns_scenario():
    raw = {
        "models": [
            {"id": "kimi-k4", "internal_id": "k4-agent", "name": "Kimi K4 Agent"},
            {"id": "kimi-k4-chat", "internal_id": "k4-chat", "name": "Kimi K4 Chat"},
            {"id": "kimi-custom", "internal_id": "kc", "scenario": "SCENARIO_CUSTOM"},
        ]
    }
    parsed = {m.id: m for m in catalog_sync.parse_kimi_models(raw)}
    assert parsed["kimi-k4"].internal == {"id": "k4-agent", "scenario": "SCENARIO_OK_COMPUTER"}
    assert parsed["kimi-k4-chat"].internal == {"id": "k4-chat", "scenario": "SCENARIO_CHAT"}
    assert parsed["kimi-custom"].internal == {"id": "kc", "scenario": "SCENARIO_CUSTOM"}


def test_parse_deepseek_models_updates_display_for_single_flagship():
    parsed = catalog_sync.parse_deepseek_models({"data": {"display_name": "DeepSeek V4.2"}})
    assert len(parsed) == 1
    assert parsed[0].id == "deepseek-v4.1-flash"
    assert parsed[0].display == "DeepSeek V4.2"

    multi = catalog_sync.parse_deepseek_models({"models": [
        {"id": "deepseek-v4.1-flash", "name": "V4.1 Flash"},
        {"id": "deepseek-v5", "name": "V5", "reasoning": True},
    ]})
    assert [m.id for m in multi] == ["deepseek-v4.1-flash", "deepseek-v5"]


# ── Safe upsert & 4-tier merge precedence ────────────────────────────────────
def test_upsert_respects_four_tier_precedence_and_no_auto_promotion():
    cfg_before = models_config.load(force=True)
    default_glm = cfg_before["platforms"]["chatglm"]["default_model"]
    chains_before = json.dumps(cfg_before["fallback_chains"], sort_keys=True)

    # 1) New model added as discovered, never promoted to default or fallback_chains.
    res = models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.5", "display": "GLM 5.5", "internal": {"selected_model": "glm-5.5"},
         "variants": ["low", "medium", "high"], "source": "discovered"},
    ])
    assert res["added"] == ["GLM-5.5"]
    cfg_after = models_config.load(force=True)
    assert cfg_after["platforms"]["chatglm"]["default_model"] == default_glm
    assert json.dumps(cfg_after["fallback_chains"], sort_keys=True) == chains_before
    assert cfg_after["models"]["GLM-5.5"]["discovery"]["status"] == "discovered"
    assert cfg_after["models"]["GLM-5.5"]["internal"]["selected_model"] == "glm-5.5"

    # 2) Lower-priority remote_rule cannot overwrite discovered model.
    res2 = models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.5", "display": "Remote Name", "internal": {"selected_model": "glm-old"},
         "source": "remote_rule"},
    ])
    assert res2["skipped"] == ["GLM-5.5"]
    assert models_config.model_entry("GLM-5.5")["internal"]["selected_model"] == "glm-5.5"

    # 3) User-authored/built-in record keeps explicit selector and is never hijacked.
    res3 = models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.4", "display": "Upstream Renamed", "internal": {"selected_model": "glm-hijack"},
         "source": "discovered"},
        {"id": "kimi-k3", "display": "Hijack Kimi", "internal": {"selected_model": "nope"},
         "source": "discovered"},
    ])
    assert "kimi-k3" in res3["skipped"]
    assert models_config.model_entry("GLM-5.4")["internal"]["selected_model"] == "glm-5.4"
    assert models_config.model_entry("kimi-k3")["provider"] == "kimi"


def test_upsert_respects_catalog_empty_and_retired_glm_5_3():
    res = models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.3", "internal": {"selected_model": "glm-5.3"}},
    ])
    assert res["added"] == []
    assert "GLM-5.3" not in models_config.load(force=True)["models"]

    models_config.save({
        "schema_version": 2,
        "models": {},
        "platforms": {"chatglm": {"prefixes": ["glm"], "default_model": ""}},
        "fallback_chains": {},
    })
    res_empty = models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.5", "internal": {"selected_model": "glm-5.5"}},
    ])
    assert res_empty["added"] == []
    assert models_config.load(force=True)["models"] == {}


def test_smoke_pass_promotes_discovered_to_smoke_passed():
    models_config.upsert_discovered_models("qwen", [
        {"id": "qwen4-max", "display": "Qwen4 Max", "internal": {"id": "qwen4-max"}},
    ])
    assert models_config.model_entry("qwen4-max")["discovery"]["status"] == "discovered"
    assert models_config.mark_model_smoke_passed("qwen4-max") is True
    assert models_config.model_entry("qwen4-max")["discovery"]["status"] == "smoke_passed"
    assert models_config.mark_model_smoke_passed("qwen4-max") is False
    assert models_config.mark_model_smoke_passed("qwen3.7-plus") is False


# ── TTL caching, single-flight, and fail-closed manager ──────────────────────
def test_sync_manager_ttl_force_and_error_isolation(monkeypatch):
    now = [1000.0]
    calls = {"qwen": 0, "kimi": 0}

    def ok_qwen(store, registry):
        calls["qwen"] += 1
        return [catalog_sync.DiscoveredModel(
            id="qwen4-plus", provider="qwen", display="Qwen4 Plus", internal={"id": "qwen4-plus"},
        )]

    def broken_kimi(store, registry):
        calls["kimi"] += 1
        raise RuntimeError("upstream changed")

    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {"qwen": ok_qwen, "kimi": broken_kimi})
    mgr = catalog_sync.CatalogSyncManager(clock=lambda: now[0])

    first = mgr.sync(None, None, force=False, include_remote_rules=False, ttl_s=60)
    assert first["ok"] is False
    assert first["added"]["qwen"] == ["qwen4-plus"]
    assert "kimi" in first["errors"]
    assert calls == {"qwen": 1, "kimi": 1}

    # Within TTL: qwen served from cache; failed kimi retries.
    now[0] += 30
    second = mgr.sync(None, None, provider="qwen", force=False, include_remote_rules=False, ttl_s=60)
    assert second["providers"]["qwen"]["status"] == "cached"
    assert calls["qwen"] == 1

    # force=True bypasses TTL.
    third = mgr.sync(None, None, provider="qwen", force=True, include_remote_rules=False, ttl_s=60)
    assert third["providers"]["qwen"]["status"] == "ok"
    assert calls["qwen"] == 2


def test_sync_manager_single_flight_per_provider(monkeypatch):
    calls = {"n": 0}
    gate = threading.Event()
    entered = threading.Event()

    def slow_probe(store, registry):
        calls["n"] += 1
        entered.set()
        gate.wait(timeout=2)
        return [catalog_sync.DiscoveredModel(id="qwen4-sf", provider="qwen", internal={"id": "qwen4-sf"})]

    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {"qwen": slow_probe})
    mgr = catalog_sync.CatalogSyncManager()
    t1 = threading.Thread(target=lambda: mgr.sync(None, None, provider="qwen", include_remote_rules=False, ttl_s=60))
    t1.start()
    assert entered.wait(timeout=2)
    t2 = threading.Thread(target=lambda: mgr.sync(None, None, provider="qwen", include_remote_rules=False, ttl_s=60))
    t2.start()
    time.sleep(0.05)
    gate.set()
    t1.join(timeout=2)
    t2.join(timeout=2)
    assert calls["n"] == 1


# ── Adapter & relay integration ──────────────────────────────────────────────
def test_kimi_internal_models_honors_explicit_scenario():
    models_config.upsert_discovered_models("kimi", [
        {"id": "kimi-k4-new", "internal": {"id": "k4-new-wire", "scenario": "SCENARIO_OK_COMPUTER"}},
    ])
    cands = kimi_client._internal_models("kimi-k4-new", has_tools=False)
    assert cands[0] == ("k4-new-wire", "SCENARIO_OK_COMPUTER")


def test_qwen_relay_sanitize_qwen_models_strips_extra_fields():
    raw = {
        "data": [
            {
                "id": "qwen4-max",
                "name": "Qwen4 Max",
                "secret_token": "MUST_NOT_LEAK",
                "info": {
                    "meta": {
                        "capabilities": {"vision": True, "thinking": False, "unknown": "x"},
                        "max_context_length": 131072,
                        "max_output_tokens": 32768,
                    }
                },
            }
        ]
    }
    clean = qwen_relay.sanitize_qwen_models(raw)
    assert clean == {
        "data": [
            {
                "id": "qwen4-max",
                "name": "Qwen4 Max",
                "info": {
                    "meta": {
                        "capabilities": {"vision": True, "thinking": False},
                        "max_context_length": 131072,
                        "max_output_tokens": 32768,
                    }
                },
            }
        ]
    }


def test_yuanbao_fetch_model_catalog_uses_running_relay(monkeypatch):
    from webai2api.browser_session import state as relay_state

    monkeypatch.setattr(relay_state, "read_state", lambda acc_id: {"port": 49999})
    monkeypatch.setattr(relay_state, "relay_token", lambda acc_id: "tok-yb")

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, n=-1):
            return json.dumps({"models": [{"id": "hy", "modes": []}]}).encode("utf-8")

    captured = {}
    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["token"] = req.headers.get("X-relay-token") or req.headers.get("X-Relay-token")
        return _FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = YuanbaoWebClient(YuanbaoWebConfig(account_id="acc-yb-1"))
    data = client.fetch_model_catalog(start_relay=False)
    assert data == {"models": [{"id": "hy", "modes": []}]}
    assert captured["url"] == "http://127.0.0.1:49999/models"


# ── Internal API & ProviderRegistry shape ────────────────────────────────────
def test_provider_model_entry_keeps_builtin_shape_and_exposes_discovered():
    builtin = ProviderRegistry._model_entry("GLM-5.4", "chatglm")
    assert "name" not in builtin
    assert "discovery" not in builtin

    models_config.upsert_discovered_models("chatglm", [
        {"id": "GLM-5.5", "display": "GLM 5.5 Beta", "internal": {"selected_model": "glm-5.5"}},
    ])
    discovered = ProviderRegistry._model_entry("GLM-5.5", "chatglm")
    assert discovered["name"] == "GLM 5.5 Beta"
    assert discovered["discovery"] == {"source": "discovered", "status": "discovered"}


def test_internal_discover_endpoint_auth_and_payload(tmp_path, monkeypatch):
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a, **kw: None)
    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {
        "qwen": lambda store, registry: [
            catalog_sync.DiscoveredModel(
                id="qwen4-api", provider="qwen", display="Qwen4 API", internal={"id": "qwen4-api"},
            )
        ]
    })
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.discover")
    registry = ProviderRegistry(store, logger)
    token = "secret-discover-tok"
    app = build_app(store, registry, logger, headless=True, internal_token=token)
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))

    assert client.post("/internal/models/discover").status_code == 401
    resp = client.post(
        "/internal/models/discover",
        headers={"Authorization": f"Bearer {token}"},
        json={"provider": "qwen", "force": True, "include_remote_rules": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["added"]["qwen"] == ["qwen4-api"]
    assert any(m["id"] == "qwen4-api" and m["discovery"]["status"] == "discovered" for m in body["models"])
    meta = client.get("/internal/meta", headers={"Authorization": f"Bearer {token}"}).json()
    assert meta["capabilities"]["model_discovery"] == {"supported": True, "structured": True}
    store.close()


def test_sync_manager_runs_multiple_providers_in_parallel(monkeypatch):
    barrier = threading.Barrier(2, timeout=2.0)

    def make_probe(prov: str, mid: str):
        def _probe(store, registry):
            barrier.wait()
            return [catalog_sync.DiscoveredModel(
                id=mid, provider=prov, display=mid, internal={"id": mid},
            )]
        return _probe

    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {
        "qwen": make_probe("qwen", "qwen4-par"),
        "kimi": make_probe("kimi", "kimi-k4-par"),
    })
    mgr = catalog_sync.CatalogSyncManager()
    res = mgr.sync(None, None, force=True, include_remote_rules=False, ttl_s=60)
    assert res["ok"] is True
    assert res["added"]["qwen"] == ["qwen4-par"]
    assert res["added"]["kimi"] == ["kimi-k4-par"]


def test_v1_models_triggers_ttl_sync_only_when_auto_discover_enabled(tmp_path, monkeypatch):
    calls = {"n": 0}

    def probe_qwen(store, registry):
        calls["n"] += 1
        return [catalog_sync.DiscoveredModel(
            id="qwen4-refresh", provider="qwen", display="Qwen4 Refresh", internal={"id": "qwen4-refresh"},
        )]

    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a, **kw: None)
    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {"qwen": probe_qwen})
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.v1models")
    registry = ProviderRegistry(store, logger)
    token = "secret-v1-tok"
    app = build_app(store, registry, logger, headless=True, internal_token=token)
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
    headers = {"Authorization": f"Bearer {token}"}

    # Default build_app keeps auto_discover_models=False (zero probe calls).
    r0 = client.get("/v1/models", headers=headers)
    assert r0.status_code == 200
    assert calls["n"] == 0
    assert not any(m["id"] == "qwen4-refresh" for m in r0.json()["data"])

    # When enabled (create_default_app), /v1/models runs TTL-cached discovery.
    app.state.auto_discover_models = True
    r1 = client.get("/v1/models", headers=headers)
    assert r1.status_code == 200
    assert calls["n"] == 1
    found = [m for m in r1.json()["data"] if m["id"] == "qwen4-refresh"]
    assert len(found) == 1
    assert found[0]["name"] == "Qwen4 Refresh"
    assert found[0]["discovery"] == {"source": "discovered", "status": "discovered"}

    # Subsequent refresh within TTL reuses cache without re-probing.
    r2 = client.get("/v1/models", headers=headers)
    assert r2.status_code == 200
    assert calls["n"] == 1
    store.close()


def test_sync_manager_applies_failure_and_429_cooldown(monkeypatch):
    now = [10000.0]
    calls = {"ds": 0, "glm": 0}

    def rate_limited(store, registry):
        calls["ds"] += 1
        raise RuntimeError("HTTP Error 429: Too Many Requests")

    def boom(store, registry):
        calls["glm"] += 1
        raise RuntimeError("HTTP Error 404: NOT FOUND")

    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {"deepseek": rate_limited, "chatglm": boom})
    mgr = catalog_sync.CatalogSyncManager(clock=lambda: now[0])

    first = mgr.sync(None, None, force=False, include_remote_rules=False, ttl_s=60)
    assert first["ok"] is False
    assert calls == {"ds": 1, "glm": 1}

    # After 10 minutes both are still cooling down (no upstream spam).
    now[0] += 600
    second = mgr.sync(None, None, force=False, include_remote_rules=False, ttl_s=60)
    assert second["ok"] is True
    assert second["providers"]["deepseek"]["status"] == "cooldown"
    assert second["providers"]["chatglm"]["status"] == "cooldown"
    assert calls == {"ds": 1, "glm": 1}

    # After 35 minutes: 404 cooldown (30m) expired, 429 cooldown (2h) still active.
    now[0] += 1500
    third = mgr.sync(None, None, force=False, include_remote_rules=False, ttl_s=60)
    assert third["providers"]["deepseek"]["status"] == "cooldown"
    assert third["providers"]["chatglm"]["status"] == "error"
    assert calls == {"ds": 1, "glm": 2}

    # force=True bypasses cooldown.
    mgr.sync(None, None, provider="deepseek", force=True, include_remote_rules=False, ttl_s=60)
    assert calls["ds"] == 2


def test_unverified_rest_probers_do_not_hit_network_by_default(monkeypatch):
    monkeypatch.delenv("WAPI_EXPERIMENTAL_REST_DISCOVERY", raising=False)
    store = SimpleNamespace(
        list_accounts=lambda prov: [
            {"id": f"acc-{prov}", "provider": prov, "enabled": 1, "health": "ok", "auth_token": "tok"}
        ]
    )

    def fail_urlopen(*args, **kwargs):
        raise AssertionError("unverified prober must not hit network by default")

    monkeypatch.setattr("urllib.request.urlopen", fail_urlopen)
    assert catalog_sync.probe_deepseek(store, None) == []
    assert catalog_sync.probe_chatglm(store, None) == []
    assert catalog_sync.probe_kimi(store, None) == []


def test_probe_qwen_skips_direct_http_to_qwen_ai_on_windows_without_relay(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.delenv("WAPI_EXPERIMENTAL_REST_DISCOVERY", raising=False)
    monkeypatch.setattr("webai2api.qwen_relay.read_state", lambda _acc_id: {})

    def fail_http_get_json(*args, **kwargs):
        raise AssertionError("probe_qwen must not send direct HTTP to chat.qwen.ai on Windows without relay")

    monkeypatch.setattr(catalog_sync, "_http_get_json", fail_http_get_json)
    store = SimpleNamespace(
        list_accounts=lambda prov: [
            {
                "id": "acc-qwen",
                "provider": "qwen",
                "enabled": 1,
                "health": "ok",
                "auth_token": "tok",
                "base_url": "https://chat.qwen.ai",
            }
        ]
    )
    assert catalog_sync.probe_qwen(store, None) == []


def test_v1_models_refresh_query_forces_sync(tmp_path, monkeypatch):
    seen_force: list[bool] = []
    seen_default: list[bool] = []

    def fake_sync(_store, _registry, *, force=False, use_default_remote_rules=False, **_kw):
        seen_force.append(force)
        seen_default.append(use_default_remote_rules)
        return {"ok": True, "added": {}, "updated": {}, "skipped": {}, "errors": {}, "providers": {}}

    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a, **kw: None)
    monkeypatch.setattr(catalog_sync, "sync", fake_sync)
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.test.refresh")
    registry = ProviderRegistry(store, logger)
    token = "secret-refresh-tok"
    app = build_app(store, registry, logger, headless=True, internal_token=token)
    app.state.auto_discover_models = True
    app.state.remote_rules_default = True
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/v1/models", headers=headers).status_code == 200
    assert client.get("/v1/models?refresh=1", headers=headers).status_code == 200
    assert seen_force == [False, True]
    assert seen_default == [True, True]
    store.close()
