"""P4 ordered error matrix, public reasons, request ids and shared budgets."""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from webai2api import gateway as gw, models_config as mc
from webai2api.app import build_app
from webai2api.errors import FAILURE_ORDER, UpstreamChallenge, classify_failure
from webai2api.store import SCHEMA, Store


CASES = [
    (TypeError("private"), 500, "internal_error", "internal"),
    (RuntimeError("refresh_token invalid"), 401, "upstream_auth", "auth"),
    (RuntimeError("HTTP 401 Unauthorized"), 401, "upstream_auth", "auth"),
    (RuntimeError("captcha"), 403, "challenge_required", "unknown"),
    (RuntimeError("HTTP 403 forbidden"), 403, "challenge_required", "unknown"),
    (RuntimeError("HTTP 429 too many"), 429, "rate_limited", "rate"),
    (RuntimeError("timed out"), 504, "upstream_timeout", "network"),
    (RuntimeError("Connection refused"), 503, "upstream_network", "network"),
    (RuntimeError("quota"), 402, "quota_exhausted", "unknown"),
    (RuntimeError("content sensitive"), 400, "content_filtered", "content"),
    (RuntimeError("banned"), 502, "account_banned", "banned"),
    (RuntimeError("HTTP 500"), 502, "upstream_server", "server"),
    (RuntimeError("opaque private error"), 502, "unknown_upstream", "unknown"),
]


@pytest.mark.parametrize("exc,status,reason,legacy", CASES)
def test_single_ordered_table(exc, status, reason, legacy):
    failure = classify_failure(exc)
    assert (failure.http_status, failure.code, failure.reason) == (status, "upstream_error", reason)
    assert gw._classify_error(exc) == legacy
    assert gw._friendly_error(exc) == (status, failure.template)
    assert str(exc) not in failure.template


def test_exact_thirteen_rows_and_document_triples():
    assert len(FAILURE_ORDER) == 13
    text = (Path(__file__).parents[1] / "docs/项目说明书.md").read_text(encoding="utf-8")
    rows = [line.split("|") for line in text.splitlines()
            if line.startswith("| ") and line.split("|")[1].strip().isdigit()]
    triples = [(int(row[3].strip()), row[4].strip(), row[5].strip()) for row in rows]
    assert triples == [(r.http_status, r.code, r.reason) for r in FAILURE_ORDER]


@pytest.mark.parametrize("text,status,reason,legacy", [
    ("40003 Authorization Failed (invalid token)", 401, "upstream_auth", "auth"),
    ("Authorization Failed", 401, "upstream_auth", "auth"),
    ("invalid token", 401, "upstream_auth", "auth"),
    ("验证码", 403, "challenge_required", "unknown"),
    ("人机", 403, "challenge_required", "unknown"),
    ("封号 违规", 400, "content_filtered", "content"),
    ("封号 timeout", 504, "upstream_timeout", "network"),
    ("封号 401", 401, "upstream_auth", "auth"),
    ("403 429", 403, "challenge_required", "unknown"),
    ("PoW challenge Connection refused", 503, "upstream_network", "network"),
    ("PoW challenge code=40003", 401, "upstream_auth", "auth"),
    ("challenge", 502, "unknown_upstream", "unknown"),
    ("140103 142903 150003 1400030", 502, "unknown_upstream", "unknown"),
])
def test_precedence_changes_and_non_digit_boundaries(text, status, reason, legacy):
    row = classify_failure(RuntimeError(text))
    assert (row.http_status, row.reason, row.legacy_kind) == (status, reason, legacy)


def test_typed_challenge_does_not_depend_on_text():
    row = classify_failure(UpstreamChallenge("interactive requirement"))
    assert (row.reason, row.failover, row.cooldown_s) == ("challenge_required", "pool", 30)


def test_error_accepts_headers_without_changing_json_shape():
    r = gw._error(401, "safe", "upstream_error", reason="upstream_auth", headers={"X-Test": "yes"})
    assert r.headers["X-Test"] == "yes" and r.headers["X-Webai-Reason"] == "upstream_auth"
    assert json.loads(r.body) == {"error": {"message": "safe", "type": "upstream_error", "code": "upstream_error"}}


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a: None)
    monkeypatch.setattr("webai2api.model_discovery.register_all", lambda: None)
    monkeypatch.setattr("webai2api.model_discovery.bind_store", lambda *a: None)
    stores = []
    def make(exc=None, *, models=None, accounts=None, headless=False):
        store = Store(tmp_path / f"service-{len(stores)}.db")
        stores.append(store)
        key = store.add_key("test", models=models, accounts=accounts)
        state = SimpleNamespace(calls=[], picks=[], auth_bad=0, auth_ok=0, disabled=set(), cds={}, ac=None)
        ac = SimpleNamespace(account={"id": "a", "name": "offline", "provider": "fake"}, bad=[], good=0)
        def ok():
            ac.good += 1
        ac.mark_ok = ok
        ac.mark_bad = lambda *a, **kw: ac.bad.append((a, kw))
        ac.healthy = lambda: True
        def chat(payload):
            state.calls.append(dict(payload))
            if exc:
                raise exc
            return {"model": payload.get("model", "m"), "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}]}
        def stream(payload):
            result = chat(payload)
            yield "data: " + json.dumps({"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]}) + "\n\n"
        ac.client = SimpleNamespace(chat_completion=chat, stream_chat_completion=stream)
        state.ac = ac
        def pick(model, **kw):
            state.picks.append((model, kw))
            return None if kw.get("exclude") else state.ac
        def bad(*a):
            state.auth_bad += 1
        def auth_ok(*a):
            state.auth_ok += 1
        reg = SimpleNamespace(pick=pick, pick_by_id=lambda _: state.ac, note_auth_failure=bad,
                              note_auth_ok=auth_ok, disabled_providers=lambda: state.disabled,
                              cooldowns=lambda: state.cds, available=lambda: [ac], model_catalog=lambda: [])
        app = build_app(store, reg, logging.getLogger("matrix-test"), headless=headless,
                        internal_token="test-internal" if headless else "")
        state.app, state.store, state.key, state.reg = app, store, key, reg
        state.client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), raise_server_exceptions=False)
        state.headers = {"Authorization": "Bearer " + key["key"]}
        state.payload = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        return state
    yield make
    for store in stores:
        store.close()


@pytest.mark.parametrize("text,status", [("captcha", 403), ("quota exhausted", 402)])
@pytest.mark.parametrize("stream", [False, True])
def test_challenge_and_quota_pool_only_never_retry_inplace(service, monkeypatch, text, status, stream):
    h = service(RuntimeError(text))
    monkeypatch.setattr(gw, "_hop_targets", lambda *a: ["must-not-hop"])
    r = h.client.post("/v1/chat/completions", json={**h.payload, "stream": stream}, headers=h.headers)
    assert r.status_code == status and len(h.calls) == 1
    assert len(h.picks) == 2  # one initial account + one pool failover, no inplace or model hop
    assert len(h.ac.bad) == 1 and h.ac.bad[0][0] == (30,)
    assert h.auth_bad == 0 and h.auth_ok == 1
    assert h.store.recent_usage()[0]["retry_reasons"] == "[]"


@pytest.mark.parametrize("stream", [False, True])
def test_two_401_messages_and_api_key_401_distinguishable(service, stream):
    for text, fragment in [("refresh_token expired", "账号凭证已失效"), ("401 Unauthorized", "账号未登录或登录已过期")]:
        h = service(RuntimeError(text))
        r = h.client.post("/v1/chat/completions", json={**h.payload, "stream": stream}, headers=h.headers)
        assert r.status_code == 401 and r.headers["X-Webai-Reason"] == "upstream_auth"
        assert fragment in r.json()["error"]["message"]
        assert r.json()["error"]["code"] == "upstream_error" and h.auth_bad == 1
        assert h.ac.bad[0][0] == (600,)
    r = h.client.post("/v1/chat/completions", json=h.payload)
    assert r.status_code == 401 and r.headers["X-Webai-Reason"] == "api_key_invalid"
    assert r.json()["error"]["code"] == "authentication_error"


@pytest.mark.parametrize("kind,status,code,reason", [
    ("key_disabled", 403, "permission_error", "key_forbidden"),
    ("model_denied", 403, "permission_error", "key_model_denied"),
    ("account_denied", 403, "permission_error", "key_account_denied"),
    ("too_large", 413, "request_too_large", "request_too_large"),
    ("json", 400, "invalid_request_error", "invalid_request_error"),
    ("missing", 400, "invalid_request_error", "invalid_request_error"),
    ("pool", 500, "internal_error", "pool_error"),
    ("disabled", 503, "unavailable", "provider_disabled"),
    ("cooling", 429, "rate_limit_error", "pool_cooling"),
    ("expired", 401, "authentication_error", "account_unavailable"),
    ("empty", 503, "unavailable", "no_account_available"),
])
def test_local_exits_keep_codes_and_add_reason(service, monkeypatch, kind, status, code, reason):
    h = service(models=["other"] if kind == "model_denied" else None,
                accounts=["a"] if kind == "account_denied" else None)
    headers, data = dict(h.headers), {"json": h.payload}
    if kind == "key_disabled":
        h.store.set_key_enabled(h.key["id"], False)
    elif kind == "account_denied":
        headers["x-account-id"] = "b"
    elif kind == "too_large":
        headers["content-length"] = str(gw.MAX_BODY_BYTES + 1)
    elif kind == "json":
        data = {"content": "not-json"}
    elif kind == "missing":
        data = {"json": {}}
    elif kind == "pool":
        def fail(*a, **kw):
            raise RuntimeError("pool-private-text")
        h.reg.pick = fail
    elif kind in {"disabled", "cooling", "expired", "empty"}:
        h.ac = None
        if kind == "disabled":
            h.disabled.add("deepseek")
        elif kind == "cooling":
            h.reg.available()[0].account["provider"] = "deepseek"
            h.cds["a"] = 30
        elif kind == "expired":
            monkeypatch.setattr(h.store, "list_accounts", lambda *a: [{"enabled": 0, "health": "expired"}])
    r = h.client.post("/v1/chat/completions", headers=headers, **data)
    assert r.status_code == status, r.text
    assert r.headers["X-Webai-Reason"] == reason
    assert r.json()["error"]["code"] == code


def test_all_cooled_auth_failure_returns_relogin_not_rate_limit(service):
    """账号因 40003/401 鉴权失败被冷却时，必须提示重新登录而不是 429 限流。"""
    h = service(RuntimeError("40003 Authorization Failed (invalid token)"))
    h.ac.account["provider"] = "deepseek"
    h.ac.cooldown_left = lambda: 540
    h.ac.last_failure_reason = "upstream_auth"
    h.cds["a"] = 540
    # 模拟账号已在鉴权失败后的冷却期：下一次请求直接选号为空。
    h.reg.pick = lambda *a, **k: None
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.status_code == 401, r.text
    assert r.headers["X-Webai-Reason"] == "account_unavailable"
    body = r.json()["error"]
    assert body["type"] == "authentication_error"
    assert "登录已失效" in body["message"] and "重新登录" in body["message"]
    assert "限流" not in body["message"]


def test_request_id_propagates_to_state_payload_headers_and_hides_exceptions(service):
    h = service(TypeError("SECRET-private-exception"))
    r = h.client.post("/v1/chat/completions", json=h.payload,
                      headers={**h.headers, "X-Request-Id": "client-req.1"})
    assert r.status_code == 500 and r.headers["X-Request-Id"] == "client-req.1"
    assert "SECRET-private-exception" not in r.text and "TypeError" not in r.text
    assert h.store.recent_usage()[0]["model"] == "m"
    @h.app.get("/explode")
    async def explode():
        raise RuntimeError("SECRET-unhandled")
    r = h.client.get("/explode", headers={"X-Request-Id": "unhandled-req"})
    assert r.status_code == 500 and r.headers["X-Request-Id"] == "unhandled-req"
    assert r.json()["error"]["request_id"] == "unhandled-req"
    assert "SECRET-unhandled" not in r.text and "RuntimeError" not in r.text


def test_invalid_request_id_replaced_and_health_has_metrics(service):
    h = service()
    r = h.client.get("/health", headers={"X-Request-Id": "bad id"})
    assert len(r.headers["X-Request-Id"]) == 32
    assert "terminal.synthesized" in r.json()["stream_terminal"]


def test_usage_four_column_legacy_migration_insert_select_export(tmp_path):
    path = tmp_path / "old.db"
    additions = ",\n    attempts     INTEGER NOT NULL DEFAULT 1,\n    retry_reasons TEXT NOT NULL DEFAULT '[]',\n    model_effective TEXT NOT NULL DEFAULT '',\n    fallback_hops INTEGER NOT NULL DEFAULT 0"
    assert additions in SCHEMA
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA.replace(additions, ""))
        conn.execute("INSERT INTO usage_log(ts, model) VALUES (1, 'old')")
    for _ in range(2):  # ALTER loop must remain restart-idempotent
        store = Store(path)
        with store._conn() as conn:
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(usage_log)")}
        assert {"attempts", "retry_reasons", "model_effective", "fallback_hops"} <= columns
        store.close()
    store = Store(path)
    store.log_usage(model="requested", model_effective="effective", fallback_hops=1,
                    attempts=3, retry_reasons=["upstream_timeout", "upstream_server"])
    for row in (store.recent_usage()[0], store.export_usage()[0]):
        assert row["model"] == "requested" and row["model_effective"] == "effective"
        assert row["attempts"] == 3 and row["fallback_hops"] == 1
        assert json.loads(row["retry_reasons"]) == ["upstream_timeout", "upstream_server"]
    old = store.recent_usage()[-1]
    assert old["attempts"] == 1 and old["retry_reasons"] == "[]" and old["fallback_hops"] == 0
    store.log_usage(model="normal")
    assert store.recent_usage()[0]["model_effective"] == "normal"
    store.close()


def test_attempt_budget_five_total_and_reasons_exclude_initial():
    b = gw.AttemptBudget()
    assert b.take("not-a-retry")
    for _ in range(4):
        assert b.take("upstream_server")
    assert not b.take("ignored") and b.attempts == 5
    assert b.retry_reasons == ["upstream_server"] * 4


@pytest.fixture
def catalog(monkeypatch):
    cfg = {"models": {mid: {"provider": provider} for mid, provider in
                      [("m", "fake"), ("low", "fake"), ("lower", "fake"), ("bad", "fake"), ("foreign", "other")]},
           "quality": {"bad": {"state": "degraded"}}, "aliases": {},
           "fallback_chains": {"m": ["low", "lower"]},
           "fallback_policy": {"fake": {"enabled": True, "max_hops": 2}}}
    monkeypatch.setattr(mc, "load", lambda: cfg)
    return cfg


def test_hop_targets_filters_self_duplicates_degraded_unknown_cross_provider_allowlist(catalog):
    catalog["fallback_chains"]["m"] = ["m", "bad", "missing", "foreign", "low", "low", "lower"]
    assert gw._hop_targets("m", {"m", "low"}) == ["low"]
    assert gw._hop_targets("m", set()) == ["low", "lower"]
    catalog["fallback_policy"]["fake"]["enabled"] = False
    assert gw._hop_targets("m", set()) == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("endpoint", ["/v1/chat/completions", "/v1/messages"])
def test_model_hop_before_first_byte_headers_usage_and_anthropic_model(service, catalog, stream, endpoint):
    h = service()
    def chat(payload):
        h.calls.append(dict(payload))
        if payload["model"] == "m":
            raise RuntimeError("HTTP 500")
        return {"model": payload["model"], "choices": [{"message": {"role": "assistant", "content": "low answer"}, "finish_reason": "stop"}]}
    def chunks(payload):
        result = chat(payload)
        yield "data: " + json.dumps({"choices": [{"delta": {"content": "low answer"}, "finish_reason": "stop"}]}) + "\n\n"
    h.ac.client = SimpleNamespace(chat_completion=chat, stream_chat_completion=chunks)
    r = h.client.post(endpoint, json={**h.payload, "stream": stream}, headers=h.headers)
    assert r.status_code == 200, r.text
    assert r.headers["X-WebAI2API-Model"] == "low"
    assert r.headers["X-WebAI2API-Fallback"] == "m->low"
    assert [c["model"] for c in h.calls] == ["m", "low"]
    row = h.store.recent_usage()[0]
    assert (row["model"], row["model_effective"], row["attempts"], row["fallback_hops"]) == ("m", "low", 2, 1)
    assert json.loads(row["retry_reasons"]) == ["upstream_server"]
    if endpoint == "/v1/messages":
        assert ('"model": "low"' in r.text) if stream else r.json()["model"] == "low"


@pytest.mark.parametrize("stream", [False, True])
def test_hop_retries_share_five_attempt_budget(service, catalog, monkeypatch, stream):
    h = service(RuntimeError("HTTP 500 private"))
    async def no_sleep(*a):
        pass
    monkeypatch.setattr(gw.asyncio, "sleep", no_sleep)
    r = h.client.post("/v1/chat/completions", json={**h.payload, "stream": stream}, headers=h.headers)
    assert r.status_code == 502 and len(h.calls) == gw.MAX_ACCOUNT_TRIES == 5
    assert [c["model"] for c in h.calls] == ["m", "low", "lower", "lower", "lower"]
    assert r.headers["X-WebAI2API-Model"] == "m" and "X-WebAI2API-Fallback" not in r.headers
    row = h.store.recent_usage()[0]
    assert row["attempts"] == 5 and row["fallback_hops"] == 2
    assert json.loads(row["retry_reasons"]) == ["upstream_server"] * 4


@pytest.mark.parametrize("stream", [False, True])
def test_want_account_and_model_whitelist_prevent_hop(service, catalog, stream):
    h = service(RuntimeError("opaque failure"), models=["m"])
    r = h.client.post("/v1/chat/completions", json={**h.payload, "stream": stream},
                      headers={**h.headers, "x-account-id": "a"})
    assert r.status_code == 502 and len(h.calls) == 1
    assert h.store.recent_usage()[0]["fallback_hops"] == 0


def test_explicit_degraded_source_is_not_silently_replaced(service, catalog):
    catalog["quality"]["m"] = {"state": "degraded"}
    h = service()
    r = h.client.post("/v1/chat/completions", json=h.payload, headers=h.headers)
    assert r.status_code == 200 and r.headers["X-WebAI2API-Model"] == "m"
    assert [c["model"] for c in h.calls] == ["m"]


def test_prefix_failure_never_triggers_model_hop(service, catalog):
    h = service()
    def chunks(payload):
        h.calls.append(dict(payload))
        yield 'data: {"choices":[{"delta":{"content":"prefix"}}]}\n\n'
        raise RuntimeError("HTTP 500")
    h.ac.client.stream_chat_completion = chunks
    r = h.client.post("/v1/chat/completions", json={**h.payload, "stream": True}, headers=h.headers)
    assert r.status_code == 200 and len(h.calls) == 1
    assert r.headers["X-WebAI2API-Model"] == "m" and "X-WebAI2API-Fallback" not in r.headers
    assert r.text.count("data: [DONE]") == 1
