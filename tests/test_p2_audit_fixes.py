"""Task B model catalog, default, API and plugin audit regressions."""
from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api import models_config as mc
from webai2api.adapters.qwen.config import build_config
from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store


@pytest.fixture
def isolated_registry(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    monkeypatch.setattr(mc, "_cached", None)
    monkeypatch.setattr(mc, "_cached_path", None)
    monkeypatch.setattr(mc, "_cached_sig", ())
    monkeypatch.setattr(mc, "_cached_read_only", False)
    return path


def test_explicit_empty_v2_catalog_is_marked_and_does_not_resurrect_static_models(
    isolated_registry, tmp_path
):
    isolated_registry.write_text(
        json.dumps({"schema_version": 2, "models": {}, "prefixes": []}),
        encoding="utf-8",
    )
    cfg = mc.load(force=True)
    assert cfg["catalog_empty"] is True
    assert cfg["models"] == {}
    assert cfg["prefixes"] == []
    assert mc.provider_for("qwen9-max") == "deepseek"

    store = Store(tmp_path / "db" / "webai2api.db")
    registry = ProviderRegistry(store, __import__("logging").getLogger("catalog-empty"))
    assert registry.model_catalog() == []
    store.close()


def test_explicit_empty_prefixes_do_not_route_by_default_prefixes(isolated_registry):
    cfg = mc._normalize({})
    cfg["prefixes"] = []
    cfg["models"] = {"qwen3.7-plus": cfg["models"]["qwen3.7-plus"]}
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    loaded = mc.load(force=True)
    assert loaded["prefixes"] == []
    # Empty prefixes are user data, not a cue to fall back to DEFAULT_PREFIXES.
    assert mc.provider_for("qwen9-max") == "deepseek"
    # Explicit ownership on a registered model still wins.
    assert mc.provider_for("qwen3.7-plus") == "qwen"


def test_missing_catalog_still_uses_builtin_defaults(isolated_registry):
    assert not isolated_registry.exists()
    cfg = mc.load(force=True)
    assert cfg["catalog_empty"] is False
    assert len(cfg["models"]) == 12
    assert {"hy4", "hy4-flash", "ds"} <= set(cfg["models"])
    assert "yb-hunyuan" not in cfg["models"]
    assert mc.provider_for("qwen9-max") == "qwen"


def test_qwen_default_reads_registry_and_preserves_stored_override(monkeypatch, isolated_registry):
    cfg = mc._normalize({})
    cfg["quality"]["qwen3.7-plus"] = {"state": "verified"}
    cfg["platforms"]["qwen"]["default_model"] = "qwen3.7-plus"
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()

    class StoreStub:
        def __init__(self, value=""):
            self.value = value

        def get_setting(self, key, default=""):
            return self.value if key == "qwen_default_model" else default

    assert build_config(StoreStub(), {"id": "qwen-1"}).default_model == "qwen3.7-plus"
    assert build_config(StoreStub("user-qwen"), {"id": "qwen-1"}).default_model == "user-qwen"


def test_qwen_default_skips_degraded_and_falls_back_to_legacy(
    monkeypatch, isolated_registry, caplog
):
    cfg = mc._normalize({})
    # Default config has qwen3.8-max degraded; also degrade the other two.
    cfg["quality"]["qwen3.7-plus"] = {"state": "degraded"}
    cfg["quality"]["qwen3.8-omni-flash"] = {"state": "degraded"}
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()

    class StoreStub:
        def get_setting(self, key, default=""):
            return default

    with caplog.at_level(logging.WARNING, logger="webai2api.adapters.qwen.config"):
        assert build_config(StoreStub(), {"id": "qwen-1"}).default_model == "qwen3.8-max"
    assert "旧默认值" in caplog.text

    # When the registry default is usable, degraded entries are skipped.
    cfg["quality"]["qwen3.7-plus"] = {"state": "verified"}
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()
    assert build_config(StoreStub(), {"id": "qwen-1"}).default_model == "qwen3.7-plus"


def test_qwen_stored_override_not_rewritten_and_admin_state_syncs_display(
    isolated_registry, caplog, tmp_path
):
    cfg = mc._normalize({})
    cfg["quality"]["qwen3.7-plus"] = {"state": "verified"}
    cfg["platforms"]["qwen"]["default_model"] = "qwen3.7-plus"
    isolated_registry.write_text(json.dumps(cfg), encoding="utf-8")
    mc.reload()

    store = Store(tmp_path / "db" / "webai2api.db")
    registry = ProviderRegistry(store, logging.getLogger("admin-qwen-default"))
    app = build_app(store, registry, logging.getLogger("admin-qwen-state"))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))

    # Empty stored setting: state shows registry default without persisting it.
    state = client.get("/admin/api/state").json()
    assert state["model_defaults"]["qwen"] == "qwen3.7-plus"
    assert state["settings"]["qwen_default_model"] == "qwen3.7-plus"
    assert store.get_setting("qwen_default_model", "") == ""

    # Pre-existing persisted override is preserved and warned about, not rewritten.
    store.set_setting("qwen_default_model", "qwen3.8-max")
    with caplog.at_level(logging.WARNING, logger="admin-qwen-state"):
        state = client.get("/admin/api/state").json()
    assert state["model_defaults"]["qwen"] == "qwen3.7-plus"
    assert state["settings"]["qwen_default_model"] == "qwen3.8-max"
    assert store.get_setting("qwen_default_model", "") == "qwen3.8-max"
    assert "保留已保存的 Qwen 默认模型" in caplog.text
    store.close()


def test_admin_model_save_other_error_keeps_error_string(monkeypatch, tmp_path):
    store = Store(tmp_path / "db" / "webai2api.db")
    registry = ProviderRegistry(store, logging.getLogger("admin-models-err"))
    app = build_app(store, registry, logging.getLogger("admin-models-err-app"))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))

    def boom(_cfg):
        raise RuntimeError("disk full")

    monkeypatch.setattr(mc, "save", boom)
    response = client.post("/admin/api/models/config", json={"config": mc._normalize({})})
    body = response.json()
    assert body["ok"] is False
    assert body["error"] == "保存失败：disk full"
    assert "errors" not in body
    store.close()


def test_admin_model_save_validation_returns_errors(monkeypatch, tmp_path):
    store = Store(tmp_path / "db" / "webai2api.db")
    registry = ProviderRegistry(store, __import__("logging").getLogger("admin-models"))
    app = build_app(store, registry, __import__("logging").getLogger("admin"))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
    invalid = mc._normalize({})
    invalid["fallback_chains"]["kimi-k3"] = ["missing-model"]
    response = client.post("/admin/api/models/config", json={"config": invalid})
    body = response.json()
    assert body["ok"] is False
    assert isinstance(body.get("errors"), list)
    assert any(item["code"] == "FALLBACK_UNKNOWN" for item in body["errors"])
    assert "error" not in body
    store.close()


def test_catalog_consistency_script_checks_plugin_and_panel_sources():
    script = Path(__file__).resolve().parents[1] / "scripts" / "check_catalog_consistency.py"
    source = script.read_text(encoding="utf-8")
    assert "_plugin_models" in source
    assert "_panel_model_ids" in source
    assert "PLATFORMS.models" in source
    assert "check_catalog" in source


def _load_consistency_script():
    root = Path(__file__).resolve().parents[1]
    path = root / "scripts" / "check_catalog_consistency.py"
    spec = importlib.util.spec_from_file_location("check_catalog_consistency", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, root


def test_catalog_consistency_detects_plugin_model_prefix_and_fallback_mismatches():
    script, root = _load_consistency_script()
    plugin_source = (root / "plugin" / "src" / "providers.mjs").read_text(encoding="utf-8")
    panel_html = (root / "webai2api" / "web" / "index.html").read_text(encoding="utf-8")
    platforms = script._extract_js_object(plugin_source, "PLATFORMS")
    prefixes = script._extract_js_object(plugin_source, "MODEL_PREFIXES")
    fallbacks = script._extract_js_object(plugin_source, "MODEL_FALLBACKS")
    catalog = {
        "models": {
            mid: {"provider": provider}
            for provider, entry in platforms.items()
            for mid in (entry.get("models") or {})
        },
        "prefixes": [
            [prefix, provider]
            for provider, values in prefixes.items()
            for prefix in values
        ],
        "fallback_chains": {
            mid: list(chain)
            for entries in fallbacks.values()
            for mid, chain in entries.items()
        },
        "quality": {},
        "platforms": {},
    }

    checked, errors = script.check_catalog(
        catalog, plugin_source, {"fallback"}, panel_html
    )
    assert errors == []
    assert checked > 0

    bad_models = json.loads(json.dumps(catalog))
    bad_models["models"]["kimi-ghost"] = {"provider": "kimi"}
    _, errors = script.check_catalog(bad_models, plugin_source, {"fallback"}, panel_html)
    assert any("PLATFORMS.models" in error for error in errors)

    bad_prefixes = json.loads(json.dumps(catalog))
    bad_prefixes["prefixes"].append(["moon", "kimi"])
    _, errors = script.check_catalog(bad_prefixes, plugin_source, {"fallback"}, panel_html)
    assert any("MODEL_PREFIXES" in error for error in errors)

    bad_fallbacks = json.loads(json.dumps(catalog))
    bad_fallbacks["fallback_chains"]["kimi-k3"] = ["kimi-k2.8"]
    _, errors = script.check_catalog(
        bad_fallbacks, plugin_source, {"fallback"}, panel_html
    )
    assert any("MODEL_FALLBACKS" in error for error in errors)

    mutated_plugin = plugin_source.replace('"kimi-k3"', '"kimi-k3-renamed"')
    _, errors = script.check_catalog(catalog, mutated_plugin, {"fallback"}, panel_html)
    assert any("PLATFORMS.models" in error for error in errors)

    _, errors = script.check_catalog(catalog, plugin_source, {"fallback"}, "")
    assert any("panel" in error for error in errors)


def test_default_catalog_matches_plugin_static_tables_in_clean_checkout():
    script, root = _load_consistency_script()
    plugin_source = (root / "plugin" / "src" / "providers.mjs").read_text(encoding="utf-8")
    panel_html = (root / "webai2api" / "web" / "index.html").read_text(encoding="utf-8")
    catalog = mc.default_catalog()
    checked, errors = script.check_catalog(
        catalog, plugin_source, {"quality", "fallback"}, panel_html
    )
    assert errors == []
    assert checked > 0
    assert "deepseek-v4.1-flash" in catalog["models"]


def test_contract_d17_lists_quality_and_fallback_fields():
    contract = (
        Path(__file__).resolve().parents[1] / "docs" / "refactor" / "01-contract.md"
    ).read_text(encoding="utf-8")
    d17 = next(line for line in contract.splitlines() if "| D17 |" in line)
    assert "quality" in d17 and "fallback" in d17
