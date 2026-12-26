"""Offline Magpie registration → pinned chat, with real store, registry and gateway."""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from webai2api import catalog_sync, gateway, login, model_discovery, models_config, remote_catalog
from webai2api.adapters.deepseek import pool as deepseek_pool
from webai2api.adapters.base import ToolResponseError
from webai2api.adapters.kimi.client import KimiWebClient
from webai2api.app import build_app
from webai2api.platform import secrets
from webai2api.providers import PROVIDER_MODELS, ProviderRegistry, set_provider_enabled
from webai2api.store import Store


REGISTRATION = {"X-WebAI-Catalog": "registry"}
CHAT = "/v1/chat/completions"
MESSAGES = "/v1/messages"
MODEL = "kimi-k3"


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    for name in ("WAPI_MASTER_KEY", "WAPI_MASTER_PASSPHRASE", "WAPI_INTERNAL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    secrets.reset_cache()
    cfg = models_config._normalize({})
    monkeypatch.setattr(models_config, "load", lambda *a, **kw: cfg)
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(gateway, "_STICKY", OrderedDict())
    for name in ("register_all", "bind_registry", "bind_store"):
        monkeypatch.setattr(model_discovery, name, Mock())
    discovery = Mock(side_effect=AssertionError("provider discovery is forbidden"))
    rules = Mock(return_value={"applied": False})
    monkeypatch.setattr(catalog_sync, "sync", discovery)
    monkeypatch.setattr(catalog_sync, "mark_model_smoke_passed", Mock())
    monkeypatch.setattr(remote_catalog, "sync_if_enabled", rules)

    store = Store(tmp_path / "local.db")
    logger = logging.getLogger("offline.plugin.registration")
    registry = ProviderRegistry(store, logger)
    calls, errors = [], {}

    def offline_client(account_id, _logger):
        def chat(payload):
            calls.append((account_id, payload["model"]))
            if account_id in errors:
                raise errors[account_id]
            return {"model": payload["model"], "choices": [
                {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"},
            ]}

        def stream(payload):
            chat(payload)
            yield "data: [DONE]\n\n"

        return SimpleNamespace(chat_completion=chat, stream_chat_completion=stream,
                               request_queue=SimpleNamespace(pending=lambda: 0))

    def offline_config(_, account):
        return account["id"]

    for pool in (registry.kimi, registry.chatglm, registry.qwen, registry.yuanbao):
        monkeypatch.setattr(pool, "_build_config", offline_config)
        monkeypatch.setattr(pool, "_client_factory", offline_client)
    monkeypatch.setattr(deepseek_pool, "build_config", offline_config)
    monkeypatch.setattr(deepseek_pool, "DeepSeekWebClient",
                        lambda config, logger: offline_client(config, logger))

    def add(provider="kimi", *, ready=True, **fields):
        assert provider in PROVIDER_MODELS
        state = {"auth_token": "synthetic"} if ready else {}
        if provider == "yuanbao":
            state = {"profile": {"login": {"ok": ready}}}
        account = store.add_account(provider, "offline", state)
        if provider == "yuanbao" and ready:
            (tmp_path / "browser_profiles" / account["id"]).mkdir(parents=True)
        if fields:
            store.update_account(account["id"], **fields)
        return account["id"]

    app = build_app(store, registry, logger, headless=True, internal_token="offline-plugin")
    key_id = store.find_key("offline-plugin")["id"]
    try:
        with TestClient(app, base_url="http://127.0.0.1:18321", client=("127.0.0.1", 50000),
                        headers={"Authorization": "Bearer offline-plugin"}) as client:
            def catalog(*, register=True):
                resp = client.get("/v1/models", headers=REGISTRATION if register else {})
                assert resp.status_code == 200
                return {row["id"]: row for row in resp.json()["data"]}

            def post(aid, model=MODEL, *, endpoint=CHAT, stream=False):
                return client.post(endpoint, headers={"X-Account-Id": aid}, json={
                    "model": model, "stream": stream,
                    "messages": [{"role": "user", "content": "offline"}],
                })

            yield SimpleNamespace(
                app=app, store=store, registry=registry, cfg=cfg, key_id=key_id,
                add=add, client=client, catalog=catalog, post=post,
                calls=calls, errors=errors, rules=rules,
            )
            discovery.assert_not_called()
    finally:
        store.close()
        secrets.reset_cache()


@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
def test_five_platform_models_and_expired_pins(plugin, endpoint):
    h = plugin
    accounts = {p: h.add(p) for p in PROVIDER_MODELS}
    catalog = h.catalog()
    expected = {mid: p for p, names in PROVIDER_MODELS.items() for mid in names}
    assert len(accounts) == 5 and len(expected) == 12
    assert {mid: row["owned_by"] for mid, row in catalog.items()} == {
        mid: p + "-web" for mid, p in expected.items()
    }
    for model, provider in expected.items():
        aid = accounts[provider]
        response = h.post(aid, "webai2api/" + model, endpoint=endpoint)
        assert response.status_code == 200
        assert h.calls[-1] == (aid, model)
    assert len(h.calls) == len(expected)
    h.calls.clear()
    for provider, aid in accounts.items():
        h.store.update_account(aid, enabled=0, health="expired")
        h.registry.invalidate_accounts(provider)
    assert {mid for mid, row in h.catalog().items() if row.get("tag") == "需重新登录"} == set(expected)
    for model, provider in expected.items():
        response = h.post(accounts[provider], model, endpoint=endpoint)
        assert response.status_code == 401
        assert response.headers["X-Webai-Reason"] == "account_unavailable"
    assert h.calls == []


@pytest.mark.parametrize("provider", PROVIDER_MODELS)
@pytest.mark.parametrize(("failure", "status", "reason"), [
    ("upstream_auth", 401, "account_unavailable"),
    ("account_banned", 502, "account_banned"),
    ("rate_limited", 429, "pool_cooling"),
])
def test_metadata_edit_preserves_cooldown_and_diagnostic(plugin, monkeypatch, provider, failure, status, reason):
    h = plugin
    aid = h.add(provider)
    model = PROVIDER_MODELS[provider][0]
    pool = h.registry.pool_for_model(model)
    account = pool.pick_by_id(aid)
    account.mark_bad(exc=RuntimeError("429 rate limit"))
    account.cooldown_until = time.time() + 600
    account.last_failure_reason = failure
    monkeypatch.setattr("webai2api.store._now", lambda: account.account["updated_at"] + 1)
    h.store.update_account(aid, name="renamed")
    h.registry.invalidate_accounts(provider)
    response = h.post(aid, model)
    assert (response.status_code, response.headers["X-Webai-Reason"]) == (status, reason)
    current = pool.pick_by_id(aid)
    assert current is not account and current.account["name"] == "renamed"
    assert current.cooldown_until == account.cooldown_until
    assert current.rate_hits == account.rate_hits == 1
    assert current._rate_last == account._rate_last > 0
    assert h.calls == []


@pytest.mark.parametrize("provider", PROVIDER_MODELS)
def test_lost_keys_and_expiry_override_local_readiness_and_old_cooldown(plugin, provider):
    h = plugin
    aid = h.add(provider)
    h.add("kimi" if provider != "kimi" else "chatglm")
    model = PROVIDER_MODELS[provider][0]
    pool = h.registry.pool_for_model(model)
    account = pool.pick_by_id(aid)
    account.mark_bad(600)
    account.last_failure_reason = "rate_limited"
    for state, status, reason in [
        ("expired", 401, "account_unavailable"),
        ("keys_lost", 503, "no_account_available"),
    ]:
        h.store.update_account(aid, enabled=1, health=state)
        h.registry.invalidate_accounts(provider)
        assert model not in h.catalog(register=False)
        assert (model in h.catalog()) == (state == "expired")
        response = h.post(aid, model)
        assert (response.status_code, response.headers["X-Webai-Reason"]) == (status, reason)
        assert aid not in pool.cooldowns()
    pool.refresh()
    assert h.post(aid, model).status_code == 503
    assert h.calls == []


@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("thought", ["", "draft"])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("with_tools", [False, True])
def test_kimi_empty_turn_ends_with_visible_error_and_next_turn_recovers(
    plugin, endpoint, stream, thought, legacy, with_tools,
):
    h = plugin
    aid = h.add()
    account = h.registry.kimi.pick_by_id(aid)
    adapter = KimiWebClient.__new__(KimiWebClient)
    adapter.config = SimpleNamespace(default_model=MODEL, legacy_reasoning_in_content=legacy)
    adapter.logger = logging.getLogger("offline.kimi")
    adapter._conv_cache = Mock()
    account.client = adapter
    empty = {"text": "", "reasoning": thought, "__done__": True, "finish_seen": True}
    ok = {**empty, "text": "收到。", "reasoning": ""}
    adapter._stream_events = Mock(side_effect=[[empty], [ok]])
    tool = {"name": "lookup", "description": "fixture"}
    tools = ([{"type": "function", "function": {**tool, "parameters": {"type": "object"}}}]
             if endpoint == CHAT else [{**tool, "input_schema": {"type": "object"}}])

    def send():
        return h.client.post(endpoint, headers={"X-Account-Id": aid}, json={
            "model": "webai2api/kimi-k2.8", "stream": stream,
            "tools": tools if with_tools else [], "max_tokens": 200,
            "messages": [{"role": "user", "content": "offline"}],
        })

    response = send()
    if stream and thought:
        assert response.status_code == 200
        assert "empty_response" in response.text
        if endpoint == CHAT:
            assert response.text.count("data: [DONE]") == 1
            assert '"finish_reason": "stop"' not in response.text
        else:
            assert response.text.count("event: error") == 1
            assert "event: message_stop" not in response.text
    else:
        assert response.status_code == 422
        assert response.headers["X-Webai-Reason"] == "empty_response"
    assert "Kimi" in response.text and "正文" in response.text
    assert adapter._stream_events.call_count == 1
    row, = h.store.recent_usage()
    assert row["status"] == "error:empty_response" and row["error_code"] == "empty_response"
    assert row["attempts"] == 1
    assert row["retry_reasons"] == "[]"
    if not thought:
        assert row["completion_tokens"] == 0
    assert account.healthy()
    recovered = send()
    assert recovered.status_code == 200 and "收到。" in recovered.text
    assert adapter._stream_events.call_count == 2


def test_only_plugin_registration_preserves_expired_models_until_relogin(plugin):
    h = plugin
    aid = h.add()
    h.add("chatglm")
    before = h.catalog()
    assert before[MODEL]["owned_by"] == "kimi-web"
    assert before[MODEL]["limit"] and before[MODEL]["capabilities"]
    h.store.update_account(aid, enabled=0, health="expired")
    expired = h.catalog()
    assert expired.keys() == before.keys()
    assert expired[MODEL]["tag"] == "需重新登录"
    assert MODEL not in h.catalog(register=False)
    h.app.state.headless = False
    assert MODEL not in h.catalog()
    h.app.state.headless = True
    h.store.update_account(aid, enabled=1, health="ok")
    assert h.catalog()[MODEL] == before[MODEL]
    h.store.delete_account(aid)
    assert MODEL not in h.catalog()
    assert h.calls == []
    h.rules.assert_not_called()


def test_no_registration_for_missing_disabled_or_incomplete_accounts(plugin):
    h = plugin
    assert h.catalog() == {}
    h.add(ready=False)
    h.add(enabled=0)
    h.add(health="keys_lost")
    h.add("chatglm", enabled=0, health="expired")
    set_provider_enabled(h.store, "chatglm", False)
    assert h.catalog() == {}


@pytest.mark.parametrize("stale_records", [False, True])
def test_explicit_empty_registration_is_authoritative(plugin, stale_records):
    plugin.add()
    plugin.app.state.auto_discover_models = True
    plugin.cfg["catalog_empty"] = True
    if not stale_records:
        plugin.cfg["models"].clear()
    assert plugin.catalog() == {}
    plugin.rules.assert_not_called()


def test_registration_rejects_invalid_or_disabled_keys_before_sync(plugin):
    h = plugin
    h.app.state.auto_discover_models = True
    invalid = h.client.get("/v1/models", headers={**REGISTRATION, "Authorization": ""})
    assert invalid.status_code == 401 and invalid.headers["X-Webai-Reason"] == "api_key_invalid"
    h.store.set_key_enabled(h.key_id, False)
    disabled = h.client.get("/v1/models", headers=REGISTRATION)
    assert disabled.status_code == 403 and disabled.headers["X-Webai-Reason"] == "key_forbidden"
    h.rules.assert_not_called()


def test_registration_intersects_key_accounts_and_registered_aliases(plugin):
    h = plugin
    expired = h.add(enabled=0, health="expired")
    h.add()
    h.add("chatglm")
    h.cfg["aliases"]["saved-kimi"] = MODEL
    assert h.catalog()[MODEL].get("tag") != "需重新登录"
    h.store.update_key(h.key_id, accounts=[expired], models=["saved-kimi", "GLM-5.4"])
    catalog = h.catalog()
    assert list(catalog) == [MODEL]
    assert catalog[MODEL]["tag"] == "需重新登录"
    h.store.update_key(h.key_id, accounts=["deleted-account"])
    assert h.catalog() == {}


@pytest.mark.parametrize(("failed", "force"), [(False, False), (True, False), (False, True)])
def test_registration_refreshes_only_data_rules_and_survives_sync_failure(plugin, failed, force):
    h = plugin
    h.add()
    h.app.state.auto_discover_models = True
    h.app.state.remote_rules_default = True
    if failed:
        h.rules.side_effect = OSError("offline")
    url = "/v1/models?refresh=1" if force else "/v1/models"
    response = h.client.get(url, headers=REGISTRATION)
    assert response.status_code == 200
    assert MODEL in {entry["id"] for entry in response.json()["data"]}
    h.rules.assert_called_once_with(h.store, use_default=True, force=force)
    assert h.calls == []


def test_slow_rules_do_not_block_local_registration_or_queue_more_syncs(plugin, monkeypatch):
    h = plugin
    aid = h.add(enabled=0, health="expired")
    h.app.state.auto_discover_models = True
    monkeypatch.setattr(gateway, "_REGISTRY_SYNC_WAIT_S", 0.1)
    release = threading.Event()
    finished = threading.Event()

    def slow_rules(*args, **kwargs):
        release.wait(3)
        finished.set()

    h.rules.side_effect = slow_rules
    try:
        assert h.catalog()[MODEL]["tag"] == "需重新登录"
        h.store.update_account(aid, enabled=1, health="ok")
        response = h.client.get("/v1/models?refresh=1", headers=REGISTRATION)
        assert response.status_code == 200
        model = next(m for m in response.json()["data"] if m["id"] == MODEL)
        assert model.get("tag") != "需重新登录"
        assert not finished.is_set()
        assert h.rules.call_count == 1
    finally:
        release.set()
        assert finished.wait(2)


def test_relogin_serves_the_same_registered_model_immediately(plugin):
    h = plugin
    aid = h.add(enabled=0, health="expired")
    assert h.catalog()[MODEL]["tag"] == "需重新登录"
    assert h.post(aid).status_code == 401
    assert h.calls == []
    # Simulate completion in the isolated database without starting a browser.
    h.store.update_account(aid, enabled=1, health="ok")
    login.write_state(aid, "success")
    assert h.client.post(f"/internal/login/claim/{aid}").status_code == 200
    assert h.catalog()[MODEL].get("tag") != "需重新登录"
    assert h.post(aid).status_code == 200
    assert h.calls == [(aid, MODEL)]


@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
def test_prefixed_registered_model_uses_pinned_account_and_key_scope(plugin, endpoint):
    h = plugin
    aid, other = h.add(), h.add()
    h.store.update_key(h.key_id, accounts=[aid], models=[MODEL])
    assert list(h.catalog()) == [MODEL]
    r = h.post(aid, "webai2api/" + MODEL, endpoint=endpoint)
    assert r.status_code == 200
    assert r.headers["X-WebAI2API-Model"] == MODEL
    assert h.store.recent_usage()[0]["account_id"] == aid
    denied = h.post(aid, "webai2api/GLM-5.4", endpoint=endpoint)
    assert denied.status_code == 403 and denied.headers["X-Webai-Reason"] == "key_model_denied"
    denied = h.post(other, MODEL, endpoint=endpoint)
    assert denied.status_code == 403 and denied.headers["X-Webai-Reason"] == "key_account_denied"
    assert h.calls == [(aid, MODEL)]


def test_explicit_catalog_id_wins_over_host_prefix(plugin):
    h = plugin
    aid = h.add("chatglm")
    name = "webai2api/" + MODEL
    h.cfg["models"][name] = models_config._new_model_entry("chatglm", name)
    assert h.catalog()[name]["owned_by"] == "chatglm-web"
    assert h.post(aid, name).status_code == 200
    assert h.calls == [(aid, name)]


@pytest.mark.parametrize(("state", "status", "reason"), [
    ("cross_provider", 503, "no_account_available"),
    ("disabled", 503, "no_account_available"),
    ("provider_disabled", 503, "provider_disabled"),
    ("expired", 401, "account_unavailable"),
    ("cooling", 429, "pool_cooling"),
    ("quota", 503, "no_account_available"),
])
def test_unavailable_pin_never_calls_client_or_switches_to_healthy_peer(plugin, state, status, reason):
    h = plugin
    aid = h.add("chatglm" if state == "cross_provider" else "kimi")
    h.add()
    if state == "disabled":
        h.store.update_account(aid, enabled=0)
    elif state == "provider_disabled":
        set_provider_enabled(h.store, "kimi", False)
    elif state == "expired":
        h.store.update_account(aid, health="expired")
    elif state == "cooling":
        h.registry.kimi.pick_by_id(aid).mark_bad(600)
    elif state == "quota":
        account = h.registry.kimi.pick_by_id(aid)
        account.daily_limit = 1
        account.mark_ok()
    r = h.post(aid)
    assert r.status_code == status
    assert r.headers["X-Webai-Reason"] == reason
    assert h.calls == []


@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
@pytest.mark.parametrize("stream", [False, True])
def test_second_pinned_request_after_401_is_rejected_locally(plugin, endpoint, stream):
    h = plugin
    aid = h.add()
    h.add()
    h.errors[aid] = RuntimeError("HTTP 401 Unauthorized")
    first = h.post(aid, endpoint=endpoint, stream=stream)
    assert first.status_code == 401 and first.headers["X-Webai-Reason"] == "upstream_auth"
    second = h.post(aid, endpoint=endpoint, stream=stream)
    assert second.status_code == 401 and second.headers["X-Webai-Reason"] == "account_unavailable"
    assert h.calls == [(aid, MODEL)]
    assert h.store.get_account_metadata(aid)["enabled"] == 1
    assert MODEL in h.catalog()


def test_two_auth_failures_only_invalidate_the_affected_pool(plugin):
    h = plugin
    aid, peer, unrelated = h.add(), h.add(), h.add("chatglm")
    target_pool, other_pool = h.registry.kimi, h.registry.chatglm
    assert target_pool.pick_by_id(aid) is not None
    retained = target_pool.pick_by_id(peer)
    retained.cooldown_until = time.time() + 600
    other = other_pool.pick_by_id(unrelated)
    other_sync = other_pool._last_sync
    assert h.registry.note_auth_failure(aid) is False
    assert h.store.get_account_metadata(aid)["enabled"] == 1
    assert h.registry.note_auth_failure(aid) is True
    disabled = h.store.get_account_metadata(aid)
    assert disabled["enabled"] == 0 and disabled["health"] == "expired"
    assert target_pool.pick_by_id(aid) is None
    assert target_pool.pick_by_id(peer) is retained and retained.cooldown_left() > 0
    assert other_pool._last_sync == other_sync
    assert other_pool.pick_by_id(unrelated) is other
    assert h.calls == []


@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("error", "status", "reason"), [
    (RuntimeError("429"), 429, "rate_limited"),
    (RuntimeError("captcha"), 403, "challenge_required"),
    (RuntimeError("HTTP 503"), 502, "upstream_server"),
    (RuntimeError("timeout"), 504, "upstream_timeout"),
    (ToolResponseError("fixture-only"), 422, "tool_required_error"),
])
def test_plugin_does_not_replay_unpinned_failure(plugin, endpoint, stream, error, status, reason):
    h = plugin
    peers = [h.add(), h.add()]
    h.errors.update(dict.fromkeys(peers, error))
    r = h.client.post(endpoint, json={
        "model": MODEL, "stream": stream,
        "_wapi_single_send": False, "_wapi_attempt_budget": 99,
        "messages": [{"role": "user", "content": "offline"}],
    })
    assert r.status_code == status and r.headers["x-webai-reason"] == reason
    assert "fixture-only" not in r.text
    assert len(h.calls) == 1 and h.calls[0][1] == MODEL
    row, = h.store.recent_usage()
    assert (row["attempts"], row["fallback_hops"], row["retry_reasons"]) == (1, 0, "[]")
    if isinstance(error, ToolResponseError):
        assert row["error_code"] == reason
        assert not h.registry.kimi.cooldowns()


def _wire(data):
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


@pytest.mark.parametrize("provider", ["chatglm", "qwen", "yuanbao", "kimi"])
@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("thinking", ["", "处理中"])
def test_plugin_rejects_empty_result_with_no_penalty(plugin, provider, endpoint, stream, thinking):
    h = plugin
    aid = h.add(provider)
    model = PROVIDER_MODELS[provider][0]
    account = h.registry.pool_for_model(model).pick_by_id(aid)
    delta = {"content": " \t", "reasoning_content": thinking}
    frames = (_wire({"choices": [{"delta": {"role": "assistant"}}]})
              + _wire({"choices": [{"delta": delta}]})
              + _wire({"choices": [{"delta": {}, "finish_reason": "stop"}]})
              + "data: [DONE]\n\n").encode()
    account.client.chat_completion = Mock(return_value={"choices": [{"message": delta}]})
    account.client.stream_chat_completion = Mock(return_value=iter([frames[:18], frames[18:]]))
    response = h.post(aid, model, endpoint=endpoint, stream=stream)
    if stream and thinking:
        assert response.status_code == 200 and thinking in response.text
        assert "empty_response" in response.text
        assert "message_stop" not in response.text and "finish_reason" not in response.text
        assert response.text.count("data: [DONE]") == int(endpoint == CHAT)
    else:
        assert response.status_code == 422
        assert response.headers["x-webai-reason"] == "empty_response"
    row, = h.store.recent_usage()
    assert row["status"] == "error:empty_response" and row["attempts"] == 1
    assert account.healthy()
    if not thinking:
        assert row["completion_tokens"] == 0


@pytest.mark.parametrize("frames", [[], [": ping\n\n"], ["data: [DONE]\n\n"]])
def test_plugin_rejects_empty_stream_without_cooling(plugin, frames):
    aid = plugin.add()
    account = plugin.registry.kimi.pick_by_id(aid)
    account.client.stream_chat_completion = Mock(return_value=iter(frames))
    r = plugin.post(aid, stream=True)
    assert r.status_code == 422 and r.headers["x-webai-reason"] == "empty_response"
    assert account.healthy()


@pytest.mark.parametrize("joined", [True, False])
@pytest.mark.parametrize("late", ["quota", "empty_response"])
def test_plugin_does_not_lose_answer_when_error_arrives_after_done(plugin, joined, late):
    aid = plugin.add()
    account = plugin.registry.kimi.pick_by_id(aid)
    chunks = [_wire({"choices": [{"delta": {"content": "已完成"}}]}),
              "data: [DONE]\n\n", _wire({"error": {"message": late, "reason": late}})]
    account.client.stream_chat_completion = Mock(return_value=iter(["".join(chunks)] if joined else chunks))
    r = plugin.post(aid, stream=True)
    assert r.status_code == 200 and "已完成" in r.text and r.text.count("[DONE]") == 1
    assert account.healthy() and plugin.store.recent_usage()[0]["status"] == "ok"


@pytest.mark.parametrize("endpoint", [CHAT, MESSAGES])
def test_plugin_stream_does_not_lose_split_unicode_or_tail(plugin, endpoint):
    aid = plugin.add("qwen")
    model = PROVIDER_MODELS["qwen"][0]
    account = plugin.registry.qwen.pick_by_id(aid)
    raw = (_wire({"choices": [{"delta": {"reasoning_content": "思考"}}]})
           + _wire({"choices": [{"delta": {"content": "结果"}}]})
           + _wire({"choices": [{"delta": {}, "finish_reason": "stop"}]})
           + "data: [DONE]\n\n").replace("\n", "\r\n").encode()
    account.client.stream_chat_completion = Mock(return_value=(bytes([b]) for b in raw))
    r = plugin.post(aid, model, endpoint=endpoint, stream=True)
    assert r.status_code == 200 and "结果" in r.text and "思考" in r.text
    assert "empty_response" not in r.text and "�" not in r.text
    if endpoint == CHAT:
        assert r.content == raw
    else:
        assert r.text.count("event: message_stop") == 1
    assert plugin.store.recent_usage()[0]["status"] == "ok"
