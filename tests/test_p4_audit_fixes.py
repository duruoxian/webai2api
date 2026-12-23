"""P4 独立审计修复回归（A1：早期 401 模型头 / 无 model 默认值；A2：共享尝试预算 / 取消 abort）。

全部离线：TestClient + 内存假账号，不发任何上游请求，不读写用户 data 目录
以外的状态（Store 落在 tmp_path）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from webai2api import gateway as gw
from webai2api import models_config as mc
from webai2api.adapters.base import (
    ATTEMPT_BUDGET_TOTAL, AbortResult, AccountClient, AttemptBudget,
    AttemptBudgetExhausted, SessionBusyError,
)
from webai2api.adapters.deepseek.services import deepseek_client as ds
from webai2api.app import build_app
from webai2api.providers import DEFAULT_MODEL
from webai2api.store import Store


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a: None)
    monkeypatch.setattr("webai2api.model_discovery.register_all", lambda: None)
    monkeypatch.setattr("webai2api.model_discovery.bind_store", lambda *a: None)
    stores = []

    def make(*, models=None):
        store = Store(tmp_path / f"p4-audit-{len(stores)}.db")
        stores.append(store)
        key = store.add_key("audit", models=models)
        ac = SimpleNamespace(
            account={"id": "a", "name": "offline", "provider": "fake"},
            bad=[],
        )
        ac.mark_ok = lambda: None
        ac.mark_bad = lambda *a, **kw: ac.bad.append((a, kw))
        ac.client = SimpleNamespace(
            chat_completion=lambda payload: {
                "choices": [
                    {"message": {"role": "assistant", "content": "ok"},
                     "finish_reason": "stop"}
                ]
            },
        )
        reg = SimpleNamespace(
            pick=lambda *a, **kw: ac,
            pick_by_id=lambda *a: ac,
            note_auth_ok=lambda *a: None,
            note_auth_failure=lambda *a: None,
            disabled_providers=lambda: set(),
            cooldowns=lambda: {},
            available=lambda: [ac],
            model_catalog=lambda: [],
        )
        app = build_app(store, reg, logging.getLogger("p4-audit"), headless=False)
        # 端点级取消测试直接驱动生成器（TestClient 无法在流中取消）。
        router = gw.create_gateway_router(store, reg, logging.getLogger("p4-audit"))
        client = TestClient(
            app, base_url="http://127.0.0.1",
            client=("127.0.0.1", 50000), raise_server_exceptions=False,
        )
        return SimpleNamespace(
            store=store, key=key, ac=ac, app=app, router=router, reg=reg,
            client=client, headers={"Authorization": "Bearer " + key["key"]},
        )

    yield make
    for store in stores:
        store.close()


def _body(model: str | None = None) -> dict:
    payload = {"messages": [{"role": "user", "content": "hi"}]}
    if model is not None:
        payload["model"] = model
    return payload


# ── 早期 401：鉴权失败也要带请求模型 ──────────────────────────────

def test_missing_key_401_uses_default_without_reading_requested_body(service):
    h = service()
    r = h.client.post("/v1/chat/completions", json=_body("audit-early-model"))
    assert r.status_code == 401
    assert r.headers["X-Webai-Reason"] == "api_key_invalid"
    # 鉴权失败不消费请求体：仅用注册默认值，不为诊断头解析用户输入。
    assert r.headers["X-WebAI2API-Model"] == gw._default_model()


def test_missing_key_401_without_model_uses_registered_default(service, monkeypatch):
    h = service()
    monkeypatch.setattr(mc, "default_model", lambda provider: "registered-default")
    r = h.client.post("/v1/chat/completions", json=_body())
    assert r.status_code == 401
    assert r.headers["X-WebAI2API-Model"] == "registered-default"


def test_missing_key_401_invalid_json_does_not_crash_and_uses_default(service):
    h = service()
    r = h.client.post(
        "/v1/chat/completions", content="{not-json",
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 401
    assert r.headers["X-WebAI2API-Model"] == gw._default_model()


def test_anthropic_missing_key_401_uses_default_model_without_reading_body(service):
    h = service()
    body = {
        "model": "audit-anthropic-model",
        "max_tokens": 8,
        "messages": [{"role": "user", "content": "hi"}],
    }
    r = h.client.post("/v1/messages", json=body)
    assert r.status_code == 401
    assert r.headers["X-WebAI2API-Model"] == gw._default_model()


def test_model_denied_403_carries_requested_model(service):
    h = service(models=["allowed-model"])
    r = h.client.post(
        "/v1/chat/completions", json=_body("other-model"), headers=h.headers
    )
    assert r.status_code == 403
    assert r.headers["X-WebAI2API-Model"] == "other-model"


# ── 无 model 的默认值：models_config 优先，缺失回落 DEFAULT_MODEL ──

def test_default_model_prefers_registered_catalog(monkeypatch):
    monkeypatch.setattr(mc, "default_model", lambda provider: "registered-default")
    assert gw._default_model() == "registered-default"


@pytest.mark.parametrize("registered", ["", None])
def test_default_model_falls_back_to_static_when_registry_empty(monkeypatch, registered):
    monkeypatch.setattr(mc, "default_model", lambda provider: registered)
    assert gw._default_model() == DEFAULT_MODEL


def test_default_model_falls_back_when_registry_raises(monkeypatch):
    def boom(provider):
        raise RuntimeError("registry broken")

    monkeypatch.setattr(mc, "default_model", boom)
    assert gw._default_model() == DEFAULT_MODEL


def test_gateway_without_model_uses_registered_default(service, monkeypatch):
    h = service()
    monkeypatch.setattr(mc, "default_model", lambda provider: "registered-default")
    r = h.client.post(
        "/v1/chat/completions", json=_body(), headers=h.headers
    )
    assert r.status_code == 200
    assert h.store.recent_usage()[0]["model"] == "registered-default"
    assert r.headers["X-WebAI2API-Model"] == "registered-default"


def test_gateway_without_model_uses_static_fallback(service, monkeypatch):
    h = service()
    monkeypatch.setattr(mc, "default_model", lambda provider: "")
    r = h.client.post(
        "/v1/chat/completions", json=_body(), headers=h.headers
    )
    assert r.status_code == 200
    assert h.store.recent_usage()[0]["model"] == DEFAULT_MODEL
    assert r.headers["X-WebAI2API-Model"] == DEFAULT_MODEL


def test_anthropic_without_model_uses_registered_default(service, monkeypatch):
    h = service()
    monkeypatch.setattr(mc, "default_model", lambda provider: "registered-default")
    body = {"max_tokens": 8, "messages": [{"role": "user", "content": "hi"}]}
    r = h.client.post("/v1/messages", json=body, headers=h.headers)
    assert r.status_code == 200
    assert r.json()["model"] == "registered-default"
    assert h.store.recent_usage()[0]["model"] == "registered-default"


# ── A2：共享 5 次尝试预算（适配器内部重试不得绕过）──────────────────
# 审计探针：网关只扣 1 次，DeepSeek 内部 rate-limit 再重试 3 次，
# 5 个网关尝试 × 3 次真实打开 = 15 次上游调用。预算必须由
# DeepSeekWebClient._open_chat_stream 在每次真实打开前消耗。

class _FakeLease:
    def release(self) -> None:
        pass


def _budget_deepseek_client() -> tuple[ds.DeepSeekWebClient, list[int]]:
    """最小可驱动的 DeepSeek 客户端：每次 _open_chat_stream 抛 429。"""
    client = ds.DeepSeekWebClient.__new__(ds.DeepSeekWebClient)
    client.logger = logging.getLogger("p4-audit-ds")
    client._bump = lambda *a, **kw: None
    client._min_interval_wait = lambda **kw: None
    client._anti_rate_limit_pause = lambda **kw: None
    client._anti_rate_limit_wait = lambda **kw: 0
    client.request_queue = SimpleNamespace(acquire=lambda name: _FakeLease())
    client._resolve_conversation = lambda payload: {
        "mode": "fresh", "session_id": "", "ds_payload": {},
        "request_payload": payload,
    }
    opens: list[int] = []

    def pow_boom():
        opens.append(1)
        raise ds.RateLimitError("HTTP 429 too many requests")

    client._get_pow_challenge = pow_boom
    return client, opens


def _budget_payload(stream: bool) -> dict:
    return {
        "model": "m",
        "stream": stream,
        "messages": [{"role": "user", "content": "hi"}],
        "_wapi_attempt_budget": AttemptBudget(),
        "_wapi_attempt_reason": "rate_limited",
    }


def test_deepseek_each_real_open_consumes_shared_budget(monkeypatch):
    monkeypatch.setattr(ds, "RATE_LIMIT_COOLDOWN_SECONDS", 0)
    client, opens = _budget_deepseek_client()
    payload = _budget_payload(stream=False)
    budget = payload["_wapi_attempt_budget"]

    # 第一次 chat_completion：内部 rate-limit 重试 3 次 = 3 次真实打开。
    with pytest.raises(ds.UpstreamAPIError) as first:
        client.chat_completion(payload)
    assert first.value.status_code == 429
    assert len(opens) == ds.MAX_RATE_LIMIT_RETRIES == 3
    assert budget.attempts == 3 and budget.remaining == 2
    # retry_reasons 记录真实重试原因（不含首发），条目数 = attempts-1。
    assert budget.retry_reasons == ["rate_limited", "rate_limited"]

    # 第二次：只允许再打开 2 次，第 6 次在碰上游之前被预算拒绝。
    with pytest.raises(AttemptBudgetExhausted):
        client.chat_completion(payload)
    assert len(opens) == ATTEMPT_BUDGET_TOTAL == 5
    assert budget.attempts == 5 and budget.remaining == 0
    assert budget.retry_reasons == ["rate_limited"] * 4


@pytest.mark.parametrize("stream", [False, True])
def test_gateway_shared_budget_bounds_upstream_opens_at_five(service, monkeypatch, stream):
    monkeypatch.setattr(ds, "RATE_LIMIT_COOLDOWN_SECONDS", 0)
    h = service()
    client, opens = _budget_deepseek_client()
    h.ac.client = client
    r = h.client.post(
        "/v1/chat/completions", json=_body("m") | {"stream": stream},
        headers=h.headers,
    )
    assert r.status_code == 429, r.text
    assert r.headers.get("X-Webai-Reason") == "attempt_budget_exhausted"
    assert len(opens) == ATTEMPT_BUDGET_TOTAL == 5
    row = h.store.recent_usage()[0]
    assert row["attempts"] == 5
    assert json.loads(row["retry_reasons"]) == ["rate_limited"] * 4
    assert row["status"] == "error:AttemptBudgetExhausted"
    # 真正的 429 记一次账号失败；预算耗尽不是账号问题，不再 mark_bad。
    assert len(h.ac.bad) == 1


# ── A2：取消 abort（daemon 线程、2s 超时、幂等、结构化日志）────────

def test_account_client_abort_defaults_to_unsupported():
    client = AccountClient(
        SimpleNamespace(id="a", name="n"), SimpleNamespace(), SimpleNamespace()
    )
    result = client.abort("req-1")
    assert isinstance(result, AbortResult)
    assert (result.status, result.request_id, result.mechanism) == (
        "unsupported", "req-1", "default",
    )
    assert result.upstream_stopped is None


def test_account_client_abort_delegates_timeout_and_normalizes_dict():
    seen = []

    class _Client:
        def abort(self, request_id, *, timeout_s=2.0):
            seen.append((request_id, timeout_s))
            return {
                "status": "stopped", "request_id": request_id,
                "mechanism": "http2-reset", "upstream_stopped": True,
                "elapsed_ms": 12,
            }

    client = AccountClient(SimpleNamespace(id="a"), _Client(), SimpleNamespace())
    assert client.abort("req-2") == AbortResult(
        "stopped", "req-2", "http2-reset", True, 12, ""
    )
    assert seen == [("req-2", 2.0)]


def test_account_client_abort_supports_legacy_signature():
    class _Old:
        def abort(self, request_id):
            return AbortResult("unknown_request", request_id, mechanism="legacy")

    client = AccountClient(SimpleNamespace(id="a"), _Old(), SimpleNamespace())
    assert client.abort("req-3").status == "unknown_request"


def test_start_abort_runs_daemon_once_without_join(monkeypatch, caplog):
    aborts = []
    ac = SimpleNamespace(
        account={"id": "acct-1"},
        abort=lambda request_id, *, timeout_s=2.0: (
            aborts.append((request_id, timeout_s)),
            AbortResult("stopped", request_id, mechanism="test", elapsed_ms=4),
        )[1],
    )
    created = []

    class _Thread:
        def __init__(self, *, target, args=(), kwargs=None, daemon=False):
            self.target, self.args = target, args
            self.kwargs, self.daemon = dict(kwargs or {}), daemon
            self.started = self.joined = False
            created.append(self)

        def start(self):
            self.started = True
            self.target(*self.args, **self.kwargs)

        def join(self):
            self.joined = True

    monkeypatch.setattr(gw.threading, "Thread", _Thread)
    started = threading.Event()
    logger = logging.getLogger("p4-audit-abort")
    with caplog.at_level(logging.INFO, logger="p4-audit-abort"):
        gw._start_abort(ac, "req-cancel", logger, started,
                        provider="fake", stop_before="streaming")
        # Event 保证同一请求只 abort 一次（幂等）。
        gw._start_abort(ac, "req-cancel", logger, started,
                        provider="fake", stop_before="streaming")

    assert len(created) == 1 and created[0].daemon is True
    assert created[0].started and not created[0].joined
    assert aborts == [("req-cancel", 2.0)]
    # 设计书 §5.11：停止前状态 → 动作 → 停止后状态三段可追溯。
    assert "event=cancel" in caplog.text
    assert "provider=fake" in caplog.text
    assert "stop_before=streaming" in caplog.text
    assert "action=abort" in caplog.text
    assert "stop_after=closed" in caplog.text
    assert "abort_status=stopped" in caplog.text
    assert "abort_elapsed_ms=4" in caplog.text


TEXT = 'data: {"choices": [{"delta": {"content": "hi"}}]}\n\n'


def _stream_request(h, request_id: str = "cancel-test") -> Request:
    raw = json.dumps({
        "model": "m", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    }).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(
        {
            "type": "http", "method": "POST", "path": "/v1/chat/completions",
            "headers": [(b"authorization", ("Bearer " + h.key["key"]).encode())],
            "state": {"request_id": request_id},
        },
        receive,
    )


def test_cancel_aborts_upstream_off_thread_and_keeps_cancelled_usage(service, caplog):
    caplog.set_level(logging.INFO)
    h = service()
    upstream_open = threading.Event()

    def stream(payload):
        yield TEXT
        # 保持上游流开启：让取消确定发生在 streaming 阶段（stop_before）。
        upstream_open.wait(2)

    h.ac.client = SimpleNamespace(stream_chat_completion=stream)
    aborts = []
    h.ac.abort = lambda request_id, *, timeout_s=2.0: (
        aborts.append((request_id, timeout_s)),
        AbortResult("stopped", request_id, mechanism="test", elapsed_ms=5),
    )[1]
    logged = threading.Event()
    original = h.store.log_usage

    def record(**kw):
        original(**kw)
        logged.set()

    h.store.log_usage = record

    async def scenario():
        endpoint = next(
            route.endpoint for route in h.router.routes
            if getattr(route, "path", "") == "/v1/chat/completions"
        )
        resp = await endpoint(_stream_request(h))
        body = resp.body_iterator
        first = await anext(body)
        # 取消分支不得写任何终止帧（0 帧）。
        assert first == TEXT and "[DONE]" not in first and '"error"' not in first
        await body.aclose()

    try:
        asyncio.run(scenario())
        assert logged.wait(2), "cancel usage background write did not complete"
        assert h.store.recent_usage()[0]["status"] == "cancelled"
        # abort 在 daemon 线程里执行，等它完成（不 join 主流程）；
        # 结构化日志是该线程的最后一步，等到它即可避免竞态。
        deadline = time.time() + 2
        while "event=cancel" not in caplog.text and time.time() < deadline:
            time.sleep(0.01)
        assert aborts == [("cancel-test", 2.0)]
        # 设计书 §5.11：停止前状态 → 动作 → 停止后状态三段可追溯。
        assert "event=cancel" in caplog.text
        assert "provider=fake" in caplog.text
        assert "stop_before=streaming" in caplog.text
        assert "action=abort" in caplog.text
        assert "stop_after=closed" in caplog.text
        assert "abort_status=stopped" in caplog.text
        assert "abort_elapsed_ms=5" in caplog.text
    finally:
        upstream_open.set()


# ── 复核补修：跨 chunk 的 bytes SSE 必须 UTF-8 安全 ─────────────────

def test_sse_event_buffer_bytes_split_multibyte_stays_intact():
    buf = gw._SSEEventBuffer()
    raw = 'data: {"error": {"message": "额度不足"}}'.encode("utf-8")
    cut = raw.index("额".encode("utf-8")) + 1  # 拆在多字节字符中间
    assert buf.feed(raw[:cut]) == []
    events = buf.feed(raw[cut:] + b"\n\n")
    assert events == ['data: {"error": {"message": "额度不足"}}']
    assert gw._error_of_event(events[0]) == "额度不足"


def test_gateway_cross_chunk_bytes_multibyte_error_keeps_classification(service):
    h = service()
    content = TEXT
    raw = 'data: {"error": {"message": "额度不足"}}'.encode("utf-8")
    cut = raw.index("额".encode("utf-8")) + 1
    chunks = [content, raw[:cut], raw[cut:] + b"\n\n"]

    def stream(payload):
        yield from chunks

    h.ac.client = SimpleNamespace(stream_chat_completion=stream)
    r = h.client.post(
        "/v1/chat/completions", json=_body("m") | {"stream": True},
        headers=h.headers,
    )
    assert r.status_code == 200
    # 原始字节逐字节透传（str chunk 由响应编码器转 UTF-8）。
    assert r.content == content.encode("utf-8") + b"".join(chunks[1:])
    row = h.store.recent_usage()[0]
    assert row["status"] == "error:upstream_stream"
    # 观察文本未被替换字符污染：分类词「额度」保留（quota → 30s 冷却）。
    assert row["error_code"] == "额度不足"
    assert h.ac.bad and h.ac.bad[0][0] == (30,)


# ── A3：I1 单活跃（single_active）/ session_busy / account_bound ──

def _platform(monkeypatch, name: str) -> None:
    """固定平台判定，避免 Linux CI 把元宝单活跃能力与 False 相与。"""
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "win32")
    monkeypatch.setattr(gw, "infer_provider", lambda model: name)


def test_pick_forwards_single_active_for_relay_platform(service, monkeypatch):
    _platform(monkeypatch, "yuanbao")
    h = service()
    seen = {}

    def pick(model, **kw):
        seen.update(kw)
        return h.ac

    h.reg.pick = pick
    r = h.client.post(
        "/v1/chat/completions", json=_body("yuanbao-x"), headers=h.headers
    )
    assert r.status_code == 200, r.text
    assert seen["single_active"] is True


def test_pick_defaults_single_active_false(service, monkeypatch):
    _platform(monkeypatch, "deepseek")
    h = service()
    seen = {}

    def pick(model, **kw):
        seen.update(kw)
        return h.ac

    h.reg.pick = pick
    r = h.client.post(
        "/v1/chat/completions", json=_body("deepseek-x"), headers=h.headers
    )
    assert r.status_code == 200, r.text
    # 默认 False：旧 registry 行为逐字不变。
    assert seen["single_active"] is False


def test_pick_compat_uses_pool_for_old_registry(service, monkeypatch):
    _platform(monkeypatch, "yuanbao")
    h = service()
    pool_calls = {}

    def legacy_pick(model, exclude=None, allowed=None, prefer=None):
        raise TypeError(
            "ProviderRegistry.pick() got an unexpected keyword argument 'single_active'"
        )

    class _Pool:
        def pick(self, **kw):
            pool_calls.update(kw)
            return h.ac

    h.reg.pick = legacy_pick
    h.reg.pool_for_model = lambda model: _Pool()
    r = h.client.post(
        "/v1/chat/completions", json=_body("yuanbao-x"), headers=h.headers
    )
    assert r.status_code == 200, r.text
    assert pool_calls["single_active"] is True


def test_all_busy_returns_409_session_busy(service, monkeypatch):
    _platform(monkeypatch, "yuanbao")
    h = service()
    h.reg.pick = lambda *a, **kw: None
    h.reg.all_busy = lambda allowed=None: True
    r = h.client.post(
        "/v1/chat/completions", json=_body("yuanbao-x"), headers=h.headers
    )
    assert r.status_code == 409
    assert r.headers["X-Webai-Reason"] == "session_busy"
    assert r.headers["X-WebAI2API-Model"] == "yuanbao-x"
    assert r.json()["error"]["code"] == "upstream_error"
    assert "另一条对话" in r.json()["error"]["message"]


def test_all_busy_pool_fallback(service, monkeypatch):
    _platform(monkeypatch, "yuanbao")
    h = service()
    h.reg.pick = lambda *a, **kw: None

    class _Pool:
        def all_busy(self, allowed=None):
            return True

    h.reg.pool_for_model = lambda model: _Pool()
    r = h.client.post(
        "/v1/chat/completions", json=_body("yuanbao-x"), headers=h.headers
    )
    assert r.status_code == 409
    assert r.headers["X-Webai-Reason"] == "session_busy"


def test_all_busy_ignored_for_non_single_active_platform(service, monkeypatch):
    _platform(monkeypatch, "deepseek")
    h = service()
    h.reg.pick = lambda *a, **kw: None
    h.reg.all_busy = lambda allowed=None: True
    r = h.client.post(
        "/v1/chat/completions", json=_body("deepseek-x"), headers=h.headers
    )
    # 非单活跃平台：busy 不参与，落到「没有可用账号」的既有 503。
    assert r.status_code == 503
    assert r.headers["X-Webai-Reason"] == "no_account_available"


def test_busy_classification_and_no_penalty():
    exc = SessionBusyError(reason="conv_hold", same_conv=True)
    assert gw._classify_error(exc) == "busy"
    assert gw._friendly_error(exc) == (409, "该账号正在处理另一条对话，请稍后重试")
    relay = RuntimeError("relay_busy: inflight")
    assert gw._classify_error(relay) == "busy"
    assert gw._friendly_error(relay)[0] == 409

    auth_calls = []
    registry = SimpleNamespace(
        logger=None,
        note_auth_failure=lambda *a: auth_calls.append(("failure", a)),
        note_auth_ok=lambda *a: auth_calls.append(("ok", a)),
    )
    ac = SimpleNamespace(account={"id": "a"}, bad=[])
    ac.mark_bad = lambda *a, **kw: ac.bad.append((a, kw))
    ac.mark_ok = lambda: ac.bad.append("ok")
    assert gw._apply_failure(registry, ac, exc) == "busy"
    # busy 不是账号健康失败：不冷却、不记 ok、不触发连续鉴权失败。
    assert ac.bad == [] and auth_calls == []


def test_stream_session_busy_returns_409_without_penalty(service, monkeypatch):
    _platform(monkeypatch, "yuanbao")
    h = service()

    def stream(payload):
        raise SessionBusyError()
        yield  # pragma: no cover  生成器语法要求

    h.ac.client = SimpleNamespace(stream_chat_completion=stream)
    r = h.client.post(
        "/v1/chat/completions", json=_body("yuanbao-x") | {"stream": True},
        headers=h.headers,
    )
    assert r.status_code == 409
    assert r.headers["X-Webai-Reason"] == "session_busy"
    assert h.ac.bad == []
    assert h.store.recent_usage()[0]["status"] == "error:SessionBusyError"


def test_account_bound_platform_never_switches_account(service, monkeypatch):
    _platform(monkeypatch, "yuanbao")
    h = service()
    calls = []

    def chat(payload):
        calls.append(payload.get("model"))
        raise RuntimeError("timeout")

    h.ac.client = SimpleNamespace(chat_completion=chat)
    r = h.client.post(
        "/v1/chat/completions", json=_body("yuanbao-x"), headers=h.headers
    )
    assert r.status_code == 504
    # 元宝按 conv_key 硬绑定账号：换号会撕裂上游会话，必须原地失败。
    assert calls == ["yuanbao-x"]


