"""Static and API contract checks for the v2 panel model editor."""
from __future__ import annotations

import json
import logging
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api import admin_api
from webai2api import models_config as mc
from webai2api import qwen_relay
from webai2api.platform import secrets as secrets_mod
from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "webai2api" / "web" / "index.html").read_text(encoding="utf-8")


def _isolate_registry(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    monkeypatch.setattr(mc, "_cached", None)
    monkeypatch.setattr(mc, "_cached_path", None)
    monkeypatch.setattr(mc, "_cached_sig", ())
    monkeypatch.setattr(mc, "_cached_read_only", False)
    return path


@pytest.fixture(autouse=True)
def _panel_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    _isolate_registry(monkeypatch, tmp_path)
    secrets_mod.reset_cache()
    monkeypatch.setattr(qwen_relay, "start_memory_guard", lambda *args, **kwargs: None)
    monkeypatch.setattr(admin_api, "_network_status", lambda: {})

    def deny_network(*args, **kwargs):
        raise AssertionError("panel contracts must not open network connections")

    monkeypatch.setattr(socket, "create_connection", deny_network)
    yield
    secrets_mod.reset_cache()


@pytest.fixture
def panel_client(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    logger = logging.getLogger("panel-regressions")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger)
    with TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)) as client:
        yield client, store
    store.close()


def _panel_requests(**input_data):
    node = shutil.which("node")
    assert node, "Node is required to execute the shipped panel functions"
    result = subprocess.run(
        [node, str(ROOT / "plugin" / "test" / "panel-regressions.test.mjs"), "--panel-probe"],
        input=json.dumps(input_data), capture_output=True, text=True, encoding="utf-8",
        cwd=ROOT, timeout=20, check=True,
    )
    return json.loads(result.stdout)["calls"]


def test_panel_editor_reads_v2_model_id_entry_shape():
    assert "Object.entries(models).filter" in HTML
    assert "entry.provider===DETAIL_PROV" in HTML
    assert "model-v2-display" in HTML
    assert "model-v2-quality" in HTML
    assert "addCatalogModel" in HTML
    assert "removeCatalogModel" in HTML
    assert "cfg.models[el.dataset.prov]" not in HTML
    assert "model-list" not in HTML[HTML.index("function renderProvModels"):HTML.index("function discoverModels")]


def test_panel_editor_save_submits_v2_model_entry_shape(tmp_path, monkeypatch):
    _isolate_registry(monkeypatch, tmp_path)
    store = Store(tmp_path / "db" / "webai2api.db")
    registry = ProviderRegistry(store, __import__("logging").getLogger("panel-v2-post"))
    app = build_app(store, registry, __import__("logging").getLogger("panel-v2-post-app"))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))

    cfg = mc._normalize({})
    qwen = cfg["models"]["qwen3.7-plus"]
    qwen["display"] = "Qwen 3.7 Plus (面板改名)"
    cfg["quality"]["qwen3.7-plus"] = {"state": "verified"}
    added = json.loads(json.dumps(cfg["models"]["qwen3.7-plus"]))
    added["display"] = "Qwen New"
    added["capabilities"] = {"input": ["text"], "output": ["text"], "reasoning": {"supported": True}}
    added["limits"] = {"context": 262144, "output": 65536}
    added["internal"] = dict(added["internal"])
    cfg["models"]["qwen-new"] = added
    del cfg["models"]["qwen3.8-omni-flash"]
    cfg["quality"].pop("qwen3.8-omni-flash", None)
    cfg["fallback_chains"].pop("qwen3.8-omni-flash", None)

    response = client.post("/admin/api/models/config", json={"config": cfg})
    body = response.json()
    assert body["ok"] is True, body
    saved = body["config"]
    assert saved["models"]["qwen3.7-plus"]["display"] == "Qwen 3.7 Plus (面板改名)"
    assert saved["models"]["qwen-new"]["provider"] == "qwen"
    assert saved["quality"]["qwen3.7-plus"]["state"] == "verified"
    assert "qwen3.8-omni-flash" not in saved["models"]
    assert "qwen3.8-omni-flash" not in saved["fallback_chains"]

    state = client.get("/admin/api/state").json()
    assert state["model_records"]["qwen-new"]["display"] == "Qwen New"
    assert state["model_records"]["qwen3.7-plus"]["quality"]["state"] == "verified"
    assert state["model_records"]["qwen3.8-max"]["quality"]["state"] == "degraded"
    assert "fallback_chains" in HTML
    assert "delete cfg.fallback_chains" in HTML
    store.close()


def test_panel_editor_posts_v2_object_and_state_has_details(tmp_path, monkeypatch):
    _isolate_registry(monkeypatch, tmp_path)
    store = Store(tmp_path / "db" / "webai2api.db")
    registry = ProviderRegistry(store, __import__("logging").getLogger("panel-v2"))
    app = build_app(store, registry, __import__("logging").getLogger("panel"))
    client = TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000))
    state = client.get("/admin/api/state").json()
    assert state["ok"] is True
    assert isinstance(state["model_records"], dict)
    assert isinstance(state["model_defaults"], dict)
    if state["model_records"]:
        entry = next(iter(state["model_records"].values()))
        assert {"provider", "display", "capabilities", "limits", "quality", "meta"} <= set(entry)
    assert "catalog_empty" in state
    store.close()


def test_panel_snippet_consumes_state_model_details():
    assert "window.__setModelCatalog" in HTML
    assert "MODEL_RECORDS[m]" in HTML
    assert "record.limits" in HTML
    assert "record.capabilities?.input" in HTML
    assert "LIMITS={" not in HTML


@pytest.mark.parametrize("first_restricted", [True, False], ids=["restricted-a", "unrestricted-a"])
def test_consecutive_key_editor_saves_preserve_b_whitelist_in_actual_put(panel_client, first_restricted):
    client, store = panel_client
    ds = store.add_account("deepseek", "DS", {})
    qw = store.add_account("qwen", "QW", {})
    first_models = ["deepseek-v4.1-flash"] if first_restricted else []
    first = store.add_key("A", accounts=[ds["id"]] if first_restricted else [], models=first_models)
    second = store.add_key("B", accounts=[qw["id"]], models=["qwen3.7-plus"])
    state = client.get("/admin/api/state").json()
    assert state["ok"] is True
    calls = _panel_requests(kind="keys", state=state, opens=[first["id"], second["id"]])
    assert len(calls) == 2
    for call in calls:
        assert call["method"] == "PUT"
        response = client.put("/admin/api" + call["path"], json=call["body"]).json()
        assert response["ok"] is True, response
    saved = {key["id"]: key for key in store.list_keys()}
    assert saved[first["id"]]["models"] == first_models
    assert saved[second["id"]]["accounts"] == [qw["id"]]
    assert saved[second["id"]]["models"] == ["qwen3.7-plus"]
    returned = client.get("/admin/api/state").json()
    assert next(key for key in returned["keys"] if key["id"] == second["id"])["models"] == ["qwen3.7-plus"]


@pytest.mark.parametrize("clear", [False, True], ids=["edit-nested-fields", "clear-nested-fields"])
def test_panel_nested_model_fields_survive_save_reload_and_state(panel_client, clear):
    client, _store = panel_client
    target = "qwen3.8-max"
    seed = mc._normalize({})
    entry = seed["models"][target]
    entry["internal"].update({"id": "old-panel-id", "scenario": "keep-scenario", "x_internal": {"keep": [1, 2]}})
    entry["quality"] = {"state": "degraded", "reason": "canonical reason", "x_review": {"keep": True}}
    entry["x_model"] = {"keep": True}
    seed["quality"][target] = {"state": "degraded", "reason": "mirror reason", "x_mirror": True}
    seed["platforms"]["qwen"]["x_platform"] = {"keep": True}
    seed["x_config"] = {"keep": ["extension"]}
    mc.save(seed)
    loaded = client.get("/admin/api/models/config").json()["config"]
    mapping = dict(loaded["internal_map"])
    if clear:
        mapping.pop(target, None)
    else:
        mapping[target] = "new-panel-id"
    calls = _panel_requests(kind="models", config=loaded, provider="qwen", edits={
        "display": {target: "Panel renamed"},
        "quality": {target: "" if clear else "verified"},
        "internalMap": "\n".join(f"{key}={value}" for key, value in mapping.items()),
    })
    assert len(calls) == 1
    call = calls[0]
    assert (call["path"], call["method"]) == ("/models/config", "POST")
    response = client.post("/admin/api/models/config", json=call["body"]).json()
    assert response["ok"] is True, response
    saved = client.get("/admin/api/models/config").json()["config"]
    expected_id = "" if clear else "new-panel-id"
    assert saved["models"][target]["internal"]["id"] == expected_id
    assert mc.internal_spec(target).id == expected_id
    if clear:
        assert target not in saved["internal_map"]
        assert "quality" not in saved["models"][target]
        assert target not in saved["quality"]
        assert mc.quality(target) == {}
    else:
        assert saved["internal_map"][target] == expected_id
        assert saved["models"][target]["quality"]["state"] == "verified"
        assert saved["quality"][target]["state"] == "verified"
        assert saved["models"][target]["quality"]["reason"] == "canonical reason"
        assert saved["models"][target]["quality"]["x_review"] == {"keep": True}
        assert saved["quality"][target]["x_mirror"] is True
    assert saved["models"][target]["display"] == "Panel renamed"
    for field in ("limits", "capabilities", "x_model"):
        assert saved["models"][target][field] == loaded["models"][target][field]
    for field in ("scenario", "chat_model_id", "model_literal", "support_functions", "x_internal"):
        assert saved["models"][target]["internal"][field] == loaded["models"][target]["internal"][field]
    for mid, original in loaded["models"].items():
        if original["provider"] != "qwen":
            assert saved["models"][mid] == original
    assert saved["platforms"] == loaded["platforms"]
    assert saved["x_config"] == loaded["x_config"]
    state_entry = client.get("/admin/api/state").json()["model_records"][target]
    assert state_entry["internal"]["id"] == expected_id
    assert state_entry["quality"] == ({} if clear else mc.quality(target))


def test_yuanbao_panel_creates_builtin_account_without_custom_probe(panel_client):
    client, store = panel_client
    before = client.get("/admin/api/models/config").json()["config"]
    calls = _panel_requests(kind="account", provider="yuanbao")
    assert len(calls) == 1, "Yuanbao must not fall into the custom-site model probe"
    call = calls[0]
    assert (call["path"], call["method"]) == ("/accounts", "POST")
    assert call["body"]["provider"] == "yuanbao"
    assert not {"models", "base_url", "api_key", "auth_token", "cookie"} & call["body"].keys()
    response = client.post("/admin/api/accounts", json=call["body"]).json()
    assert response["ok"] is True, response
    account = store.get_account(response["account"]["id"])
    assert account["provider"] == "yuanbao"
    assert not account["auth_token"] and not account["cookie"]
    from webai2api.platform_caps import caps_for
    assert caps_for(account["provider"]).login_mode == "state_only"
    assert client.get("/admin/api/models/config").json()["config"] == before
