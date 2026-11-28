"""自定义 OpenAI 兼容站点：填地址 + Key 的通用接入。"""
from __future__ import annotations

import json
import logging

from webai2api.adapters.openai_compat import OpenAICompatClient, OpenAICompatConfig
from webai2api.store import Store

TOOLS = [{
    "type": "function",
    "function": {
        "name": "write",
        "description": "写文件",
        "parameters": {
            "type": "object",
            "properties": {"filePath": {"type": "string"}},
            "required": ["filePath"],
        },
    },
}]


class FakeResp:
    def __init__(self, data: bytes = b"", lines: list[bytes] | None = None):
        self._data = data
        self._lines = lines or []

    def read(self) -> bytes:
        return self._data

    def __iter__(self):
        return iter(self._lines)


def _cfg(base: str = "https://api.example.com/v1") -> OpenAICompatConfig:
    return OpenAICompatConfig(provider="demo", base_url=base, api_key="sk-test")


def _client(cfg: OpenAICompatConfig | None = None) -> OpenAICompatClient:
    return OpenAICompatClient(cfg or _cfg(), logging.getLogger("test"))


# ── 地址容错 ──
def test_url_normalization():
    assert _cfg().chat_url == "https://api.example.com/v1/chat/completions"
    assert _cfg().models_url == "https://api.example.com/v1/models"
    # 多写一个斜杠 / 直接粘完整地址，都要能用
    assert _cfg("https://a.com/v1/").chat_url == "https://a.com/v1/chat/completions"
    assert _cfg("https://a.com/v1/chat/completions").chat_url == \
        "https://a.com/v1/chat/completions"


# ── 模型自动识别 ──
def test_list_models_from_standard_shape(monkeypatch):
    def fake_urlopen(req, timeout=0):
        return FakeResp(b'{"data":[{"id":"m1"},{"id":"m2"},{"id":"m1"}]}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert _client().list_models() == ["m1", "m2"]


def test_list_models_bare_list_shape(monkeypatch):
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=0: FakeResp(b'["a","b"]')
    )
    assert _client().list_models() == ["a", "b"]


def test_list_models_failure_is_swallowed(monkeypatch):
    def boom(req, timeout=0):
        raise OSError("no such host")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert _client().list_models() == []


# ── 工具调用：原生优先 ──
def test_native_tool_calls_passthrough(monkeypatch):
    native = {"choices": [{"message": {
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "write",
                                     "arguments": '{"filePath":"a.md"}'}}],
    }}]}

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: FakeResp(json.dumps(native).encode()),
    )
    resp = _client().chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    })
    choice = resp["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "write"


def test_native_unknown_tool_is_dropped(monkeypatch):
    native = {"choices": [{"message": {
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "rm_rf", "arguments": "{}"}}],
    }}]}
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: FakeResp(json.dumps(native).encode()),
    )
    resp = _client().chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "x"}],
        "tools": TOOLS,
    })
    assert resp["choices"][0]["finish_reason"] == "stop"


# ── 工具调用：文本标记兜底 ──
def test_markup_in_text_is_parsed(monkeypatch):
    body = {"choices": [{"message": {
        "content": '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}',
    }}]}
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: FakeResp(json.dumps(body).encode()),
    )
    resp = _client().chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    })
    assert resp["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "write"


def test_plain_text_passthrough(monkeypatch):
    body = {"choices": [{"message": {"content": "普通回答"}}]}
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: FakeResp(json.dumps(body).encode()),
    )
    resp = _client().chat_completion({"model": "demo-1",
                                      "messages": [{"role": "user", "content": "hi"}]})
    assert resp["choices"][0]["message"]["content"] == "普通回答"


# ── 流式 ──
def test_stream_text_then_markup_call(monkeypatch):
    lines = [
        b'data: {"choices":[{"delta":{"content":"\xe5\xa5\xbd"}}]}\n\n',
        ('data: ' + json.dumps(
            {"choices": [{"delta": {"content":
                                    '<<<TOOL_CALL>>>{"name":"write",'
                                    '"arguments":{"filePath":"a.md"}}'}}]}
        ) + "\n\n").encode(),
        b"data: [DONE]\n\n",
    ]
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=0: FakeResp(lines=lines)
    )
    frames = list(_client().stream_chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    }))
    body = "".join(frames)
    assert '"tool_calls"' in body
    assert "TOOL_CALL" not in body


# ── 存储与路由登记 ──
def test_store_keeps_base_url_and_lists_providers(tmp_path):
    store = Store(tmp_path / "t.db")
    store.add_account("demo", "demo", {"auth_token": "k",
                                       "base_url": "https://api.example.com/v1"})
    acc = store.list_accounts("demo")[0]
    assert acc["base_url"] == "https://api.example.com/v1"
    assert "demo" in store.list_providers()
    store.close()


def test_registry_builds_pool_for_custom_provider(tmp_path, monkeypatch):
    from webai2api import models_config
    from webai2api.providers import ProviderRegistry

    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    store = Store(tmp_path / "t.db")
    store.add_account("demo", "demo", {"auth_token": "k",
                                       "base_url": "https://api.example.com/v1"})
    models_config.register_provider("demo", ["demo-1"])

    reg = ProviderRegistry(store, logging.getLogger("test"))
    assert "demo" in reg.available_providers()
    assert reg.pool_for_model("demo-1") is reg._pools["demo"]
    store.close()


# ── 面板接口：一键接入 ──
def _admin(tmp_path):
    from fastapi.testclient import TestClient

    from webai2api.app import build_app
    from webai2api.providers import ProviderRegistry

    store = Store(tmp_path / "data" / "webai2api.db")
    reg = ProviderRegistry(store, logging.getLogger("t"))
    app = build_app(store, reg, logging.getLogger("t"))
    client = TestClient(app, base_url="http://127.0.0.1:8800",
                        client=("127.0.0.1", 50000))
    tok = client.post("/admin/api/login", json={"password": "admin"}).json()["token"]
    return store, reg, client, {"x-admin-token": tok}


def test_create_custom_provider_endpoint(tmp_path, monkeypatch):
    from webai2api import models_config
    from webai2api.adapters.openai_compat.client import OpenAICompatClient

    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(
        OpenAICompatClient, "list_models", lambda self: ["demo-1", "demo-2"]
    )

    store, reg, client, hdr = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", headers=hdr, json={
        "name": "demo", "base_url": "https://api.example.com/v1", "api_key": "sk-1",
    })
    body = r.json()
    assert body["ok"] is True, body
    assert body["models"] == ["demo-1", "demo-2"]
    assert body["probed"] is True
    assert "demo" in reg.available_providers()
    assert store.list_accounts("demo")[0]["base_url"] == "https://api.example.com/v1"
    # 前缀登记 → 模型名能路由到自定义站点
    assert models_config.provider_for("demo-1") == "demo"
    store.close()


def test_create_custom_provider_rejects_builtin_name(tmp_path):
    store, _reg, client, hdr = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", headers=hdr, json={
        "name": "kimi", "base_url": "https://x.com/v1", "api_key": "k",
    })
    assert r.json()["ok"] is False
    store.close()


def test_create_custom_provider_needs_models(tmp_path, monkeypatch):
    from webai2api import models_config
    from webai2api.adapters.openai_compat.client import OpenAICompatClient

    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(OpenAICompatClient, "list_models", lambda self: [])

    store, _reg, client, hdr = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", headers=hdr, json={
        "name": "demo2", "base_url": "https://api.example.com/v1", "api_key": "",
    })
    body = r.json()
    assert body["ok"] is False and "模型清单" in body["error"]
    store.close()


def test_native_incomplete_args_heal(monkeypatch):
    """第一轮只给一半参数，第二轮补齐——自定义站点也要能自愈。"""
    replies = [
        {"choices": [{"message": {"tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "write", "arguments": '{"content":"x"}'}}]}}]},
        {"choices": [{"message": {"tool_calls": [{
            "id": "c2", "type": "function",
            "function": {"name": "write",
                         "arguments": '{"filePath":"a.md","content":"x"}'}}]}}]},
    ]
    seen = []

    def fake_urlopen(req, timeout=0):
        seen.append(json.loads(req.data.decode("utf-8")))
        return FakeResp(json.dumps(replies.pop(0)).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    resp = _client().chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    })
    assert len(seen) == 2
    assert "缺少必填参数" in seen[1]["messages"][-1]["content"]
    calls = resp["choices"][0]["message"]["tool_calls"]
    assert json.loads(calls[0]["function"]["arguments"])["filePath"] == "a.md"
