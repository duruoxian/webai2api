"""P4 审计 A3：request-id 贯穿 app 中间件 → 网关 → 适配器（预取/续流）→ usage_log。

全部离线：TestClient + 内存假账号；适配器记录它能看到的 request id 载体
（payload `_wapi_request_id` 与 `request_id_context`），不访问网络。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from webai2api.app import build_app
from webai2api.errors import request_id_context
from webai2api.store import SCHEMA, Store


def _data(obj) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


class _RecordingClient:
    """记录每次上游调用能看到的 (payload request_id, contextvar request_id)。"""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def _record(self, payload) -> None:
        with self._lock:
            self.seen.append(
                (
                    str(payload.get("_wapi_request_id") or ""),
                    request_id_context.get(),
                )
            )

    def chat_completion(self, payload):
        self._record(payload)
        return {
            "choices": [
                {"message": {"role": "assistant", "content": "ok"},
                 "finish_reason": "stop"}
            ]
        }

    def stream_chat_completion(self, payload):
        self._record(payload)  # 预取：run_in_threadpool 复制上下文
        yield _data({"choices": [{"delta": {"content": "你好"}}]})
        self._record(payload)  # 续流：网关手动 producer 线程
        yield _data({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        yield "data: [DONE]\n\n"


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a: None)
    monkeypatch.setattr("webai2api.model_discovery.register_all", lambda: None)
    monkeypatch.setattr("webai2api.model_discovery.bind_store", lambda *a: None)
    stores = []

    def make():
        from types import SimpleNamespace

        store = Store(tmp_path / f"rid-{len(stores)}.db")
        stores.append(store)
        key = store.add_key("audit")["key"]
        client = _RecordingClient()
        ac = SimpleNamespace(
            account={"id": "a", "name": "offline", "provider": "fake"}, bad=[]
        )
        ac.mark_ok = lambda: None
        ac.mark_bad = lambda *a, **kw: ac.bad.append((a, kw))
        ac.client = client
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
        app = build_app(store, reg, logging.getLogger("rid-audit"), headless=False)
        http = TestClient(
            app, base_url="http://127.0.0.1",
            client=("127.0.0.1", 50000), raise_server_exceptions=False,
        )
        return SimpleNamespace(
            store=store, key=key, client=client, http=http,
            headers={"Authorization": "Bearer " + key},
        )

    yield make
    for store in stores:
        store.close()


def _body(stream: bool) -> dict:
    return {
        "model": "m",
        "stream": stream,
        "messages": [{"role": "user", "content": "hi"}],
    }


def test_stream_request_id_reaches_prefetch_and_continuation(service):
    h = service()
    r = h.http.post(
        "/v1/chat/completions", json=_body(True),
        headers={**h.headers, "X-Request-Id": "req-audit-stream"},
    )
    assert r.status_code == 200
    assert r.headers["X-Request-Id"] == "req-audit-stream"
    # 预取（anyio 线程池）与续流（网关 producer 线程）各一次真实上游消费。
    assert len(h.client.seen) == 2
    assert [payload_id for payload_id, _ in h.client.seen] == [
        "req-audit-stream", "req-audit-stream"
    ]
    # contextvar 也必须贯穿到续流线程（手工线程不继承，网关显式 set）。
    assert [ctx_id for _, ctx_id in h.client.seen] == [
        "req-audit-stream", "req-audit-stream"
    ]
    rows = h.store.recent_usage(request_id="req-audit-stream")
    assert len(rows) == 1 and rows[0]["request_id"] == "req-audit-stream"


def test_nonstream_request_id_reaches_adapter_and_usage(service):
    h = service()
    r = h.http.post(
        "/v1/chat/completions", json=_body(False),
        headers={**h.headers, "X-Request-Id": "req-audit-chat"},
    )
    assert r.status_code == 200
    assert r.headers["X-Request-Id"] == "req-audit-chat"
    assert h.client.seen == [("req-audit-chat", "req-audit-chat")]
    row = h.store.recent_usage(request_id="req-audit-chat")[0]
    assert row["request_id"] == "req-audit-chat"
    # export_usage 的显式 SELECT 列表同样包含 request_id。
    exported = h.store.export_usage(request_id="req-audit-chat")
    assert [item["request_id"] for item in exported] == ["req-audit-chat"]


def test_invalid_request_id_replaced_and_recorded(service):
    h = service()
    r = h.http.post(
        "/v1/chat/completions", json=_body(False),
        headers={**h.headers, "X-Request-Id": "bad id!"},
    )
    assert r.status_code == 200
    rid = r.headers["X-Request-Id"]
    assert rid != "bad id!" and len(rid) == 32
    assert h.store.recent_usage(request_id=rid)[0]["request_id"] == rid


def test_usage_request_id_filter_isolates_rows(service):
    h = service()
    for rid in ("req-a", "req-b"):
        r = h.http.post(
            "/v1/chat/completions", json=_body(False),
            headers={**h.headers, "X-Request-Id": rid},
        )
        assert r.status_code == 200
    assert [row["request_id"] for row in h.store.recent_usage(request_id="req-a")] == ["req-a"]
    assert [row["request_id"] for row in h.store.export_usage(request_id="req-b")] == ["req-b"]
    assert len(h.store.recent_usage()) == 2


def test_old_usage_table_gets_request_id_column(tmp_path):
    path = tmp_path / "old.db"
    legacy_schema = SCHEMA.replace("    request_id   TEXT NOT NULL DEFAULT '',\n", "")
    assert "request_id" not in legacy_schema
    with sqlite3.connect(path) as conn:
        conn.executescript(legacy_schema)
        conn.execute("INSERT INTO usage_log(ts, model) VALUES (1, 'old')")
    store = Store(path)
    with store._conn() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(usage_log)")}
    assert "request_id" in cols
    # 旧行回落空串，新行可按 request_id 反查。
    assert store.recent_usage(model="old")[0]["request_id"] == ""
    store.log_usage(model="new", request_id="req-old-db")
    assert store.recent_usage(request_id="req-old-db")[0]["model"] == "new"
    store.close()
