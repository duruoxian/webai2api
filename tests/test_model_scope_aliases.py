"""Model-key scopes use only registered alias equivalence, never provider prefixes."""
from __future__ import annotations

import json
import logging
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import gateway as gw, models_config as mc


ENDPOINTS = ("/v1/chat/completions", "/v1/messages")


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    cfg = mc._normalize({})
    monkeypatch.setattr(mc, "load", lambda *a, **kw: cfg)
    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(gw, "_STICKY", OrderedDict())
    key = {"id": "scope-key", "name": "scope-offline", "enabled": 1,
           "models": [], "accounts": []}
    calls, picks, usage = [], [], []

    def chat(payload):
        calls.append(dict(payload))
        return {"model": payload["model"], "choices": [
            {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"},
        ]}

    def stream(payload):
        result = chat(payload)
        yield "data: " + json.dumps({"model": result["model"], "choices": [
            {"delta": {"content": "ok"}, "finish_reason": "stop"},
        ]}) + "\n\n"
        yield "data: [DONE]\n\n"

    account = SimpleNamespace(
        account={"id": "scope-account", "name": "offline", "provider": "yuanbao"},
        client=SimpleNamespace(chat_completion=chat, stream_chat_completion=stream),
        mark_ok=lambda: None, mark_bad=lambda *a, **kw: None,
    )

    def pick(model, **kw):
        picks.append(model)
        return account

    store = SimpleNamespace(find_key=lambda value: key if value == "offline-key" else None,
                            touch_key=lambda _: None, log_usage=lambda **row: usage.append(row))
    registry = SimpleNamespace(
        pick=pick, pick_by_id=lambda _: account,
        note_auth_ok=lambda _: None, note_auth_failure=lambda _: None,
        model_catalog=lambda: [{"id": name, "object": "model"} for name in cfg["models"]],
    )
    app = FastAPI()
    app.include_router(gw.create_gateway_router(store, registry, logging.getLogger("model-scope-offline")))
    with TestClient(app) as client:
        yield SimpleNamespace(cfg=cfg, key=key, calls=calls, picks=picks, usage=usage,
                              client=client, account=account, registry=registry,
                              headers={"Authorization": "Bearer offline-key"})


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("grant,requested", [
    ("yb-deepseek-v3", "ds"), ("ds", "yb-deepseek-v3"),
    ("yb-hunyuan", "hy4-flash"), ("hy4-flash", "yb-hunyuan"),
    ("YB-DEEPSEEK-V3", "DS"),
])
def test_registered_alias_scope_is_symmetric_without_rewriting_requests(service, endpoint, stream,
                                                                        grant, requested):
    h = service
    h.key["models"] = [grant]
    response = h.client.post(endpoint, headers=h.headers, json={
        "model": requested, "stream": stream, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 200, response.text
    assert h.calls[-1]["model"] == h.picks[-1] == requested
    assert h.usage[-1]["model"] == h.usage[-1]["model_effective"] == requested
    assert response.headers["X-WebAI2API-Model"] == requested


@pytest.mark.parametrize("grant,expected", [
    ("yb-deepseek-v3", "ds"), ("ds", "ds"),
    ("yb-hunyuan", "hy4-flash"), ("hy4-flash", "hy4-flash"),
])
def test_models_list_exposes_only_the_registered_equivalent(service, grant, expected):
    service.key["models"] = [grant]
    response = service.client.get("/v1/models", headers=service.headers)
    assert response.status_code == 200
    assert [entry["id"] for entry in response.json()["data"]] == [expected]


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("grant,requested", [
    ("yb-deepseek-v3", "hy4-flash"),
    ("yb-deepseek-v3", "deepseek-v4.1-flash"),
    ("yb-deepseek-v3", "qwen3.7-plus"),
    ("ds", "ds-unregistered"),
])
def test_alias_scope_does_not_grant_same_prefix_or_another_provider(service, endpoint, grant, requested):
    service.key["models"] = [grant]
    response = service.client.post(endpoint, headers=service.headers, json={
        "model": requested, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 403
    assert response.headers["X-Webai-Reason"] == "key_model_denied"
    assert service.calls == service.picks == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("grant,requested", [
    ("yb-deepseek-v3", "ds"), ("ds", "yb-deepseek-v3"),
])
def test_explicit_custom_record_wins_over_compatibility_alias(service, endpoint, grant, requested):
    h = service
    h.cfg["models"]["yb-deepseek-v3"] = mc._new_model_entry("custom", "yb-deepseek-v3")
    h.key["models"] = [grant]
    response = h.client.post(endpoint, headers=h.headers, json={
        "model": requested, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 403
    assert h.calls == []
    listing = h.client.get("/v1/models", headers=h.headers)
    assert [entry["id"] for entry in listing.json()["data"]] == [grant]


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("grant,requested", [
    ("cycle-a", "cycle-a"), ("cycle-a", "cycle-b"),
    ("dangling", "dangling"), ("dangling", "qwen-unregistered"),
    ("invalid-shape", "invalid-shape"), ("empty-target", "empty-target"),
    ("dangling", "ds"),
])
def test_invalid_alias_scopes_fail_closed_even_for_the_same_raw_id(service, endpoint, grant, requested):
    h = service
    h.cfg["aliases"].update({
        "cycle-a": "cycle-b", "cycle-b": "cycle-a",
        "dangling": "qwen-unregistered", "invalid-shape": {"model": "ds"},
        "empty-target": "",
    })
    h.key["models"] = [grant]
    response = h.client.post(endpoint, headers=h.headers, json={
        "model": requested, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 403
    assert h.calls == []
    listing = h.client.get("/v1/models", headers=h.headers)
    assert listing.json()["data"] == []


@pytest.mark.parametrize("scope", [[" "], [""], ["missing-alias"]])
def test_unresolvable_nonempty_scope_never_becomes_unrestricted(service, scope):
    service.key["models"] = scope
    service.cfg["aliases"]["missing-alias"] = "removed-model"
    response = service.client.post("/v1/chat/completions", headers=service.headers, json={
        "model": "ds", "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 403
    listing = service.client.get("/v1/models", headers=service.headers)
    assert listing.json()["data"] == []


def test_alias_chain_with_registered_target_is_equivalent(service):
    service.cfg["aliases"].update({"old-first": "old-second", "old-second": "ds"})
    service.key["models"] = ["old-first"]
    response = service.client.post("/v1/chat/completions", headers=service.headers, json={
        "model": "old-second", "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 200
    assert service.calls[-1]["model"] == "old-second"
    listing = service.client.get("/v1/models", headers=service.headers)
    assert [entry["id"] for entry in listing.json()["data"]] == ["ds"]


def test_unregistered_literal_retains_exact_explicit_scope_without_equivalence(service):
    service.key["models"] = ["custom-pass-through"]
    response = service.client.post("/v1/chat/completions", headers=service.headers, json={
        "model": "custom-pass-through", "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 200
    assert service.calls[-1]["model"] == "custom-pass-through"


@pytest.mark.parametrize("grant", ["target", "old-target"])
def test_fallback_filters_through_the_same_registered_alias_scope(service, grant):
    cfg = service.cfg
    cfg["models"]["source"] = mc._new_model_entry("fake", "source")
    cfg["models"]["target"] = mc._new_model_entry("fake", "target")
    cfg["models"]["foreign"] = mc._new_model_entry("qwen", "foreign")
    cfg["aliases"].update({"old-target": "target", "bad-target": "removed-target"})
    cfg["fallback_policy"]["fake"] = {"enabled": True, "max_hops": 3}
    cfg["fallback_chains"]["source"] = ["old-target", "foreign"]
    assert gw._hop_targets("source", {"source", grant}) == ["target"]
    assert gw._hop_targets("source", {"source", "bad-target"}) == []


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("stream", [False, True])
def test_authorized_alias_fallback_preserves_requested_usage_and_effective_target(service, monkeypatch,
                                                                                 endpoint, stream):
    h = service
    cfg = h.cfg
    cfg["models"]["source"] = mc._new_model_entry("fake", "source")
    cfg["models"]["target"] = mc._new_model_entry("fake", "target")
    cfg["aliases"]["old-target"] = "target"
    cfg["fallback_policy"]["fake"] = {"enabled": True, "max_hops": 1}
    cfg["fallback_chains"]["source"] = ["target"]
    h.key["models"] = ["source", "old-target"]
    original_chat = h.account.client.chat_completion

    def chat(payload):
        if payload["model"] == "source":
            h.calls.append(dict(payload))
            raise RuntimeError("HTTP 500")
        return original_chat(payload)

    def stream_chat(payload):
        result = chat(payload)
        yield "data: " + json.dumps({"model": result["model"], "choices": [
            {"delta": {"content": "ok"}, "finish_reason": "stop"},
        ]}) + "\n\n"
        yield "data: [DONE]\n\n"

    def pick(model, **kw):
        h.picks.append(model)
        return None if kw.get("exclude") else h.account

    h.registry.pick = pick
    h.account.client.chat_completion = chat
    h.account.client.stream_chat_completion = stream_chat

    async def no_sleep(*a):
        pass

    monkeypatch.setattr(gw.asyncio, "sleep", no_sleep)
    response = h.client.post(endpoint, headers=h.headers, json={
        "model": "source", "stream": stream, "messages": [{"role": "user", "content": "offline"}],
    })
    assert response.status_code == 200, response.text
    assert [call["model"] for call in h.calls] == ["source", "target"]
    assert h.usage[-1]["model"] == "source"
    assert h.usage[-1]["model_effective"] == "target"
    assert h.usage[-1]["fallback_hops"] == 1
    assert response.headers["X-WebAI2API-Model"] == "target"
