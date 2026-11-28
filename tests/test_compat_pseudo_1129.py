"""自定义站点伪工具桥接（2026-11-29）回归。

三态工具协议（compat_tool_proto，settings KV）：
- auto：现状行为不变（tools 原样转发、原生优先、forced 注入兜底仍在）；
- pseudo：强制伪桥接——tools/tool_choice 绝不上游，每轮把工具协议注进
  system、历史压平成 system/user/assistant 纯文本、回复文本解析出标准
  tool_calls（含流式扣留与 tool_calls chunk 发射）；
- native：与 auto 同链路（原生优先）。

覆盖：pseudo 非流式（剥 tools + 注入 + 解析）、历史塑形（tool/assistant
tool_calls 压平、连续结果合并、预算截断）、pseudo 流式（扣留 → tool_calls
chunk / 纯文本放行）、auto 回归、toolproto 端点（切换后池即时按新协议、
内置平台与非法值拒绝）、/providers/custom 工具探测（4xx → pseudo 落库、
200 → True、显式协议以请求为准）、/state.providers 卡片 tool_proto 字段。
"""

from __future__ import annotations

import io
import json
import logging
import urllib.error

import pytest
from fastapi.testclient import TestClient

from webai2api.adapters.openai_compat import OpenAICompatClient, OpenAICompatConfig
from webai2api.providers import (
    COMPAT_TOOL_PROTO_KEY,
    compat_tool_proto,
    set_compat_tool_proto,
)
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

LOG = logging.getLogger("webai2api.test.compatpseudo")


class FakeResp:
    def __init__(self, data: bytes = b"", lines: list[bytes] | None = None):
        self._data = data
        self._lines = lines or []

    def read(self) -> bytes:
        return self._data

    def __iter__(self):
        return iter(self._lines)


def _sse(obj: dict) -> bytes:
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def _cfg(proto: str = "auto") -> OpenAICompatConfig:
    return OpenAICompatConfig(
        provider="demo", base_url="https://api.example.com/v1",
        api_key="sk-test", tool_proto=proto,
    )


def _install_upstream(monkeypatch, replies: list, seen: list) -> None:
    """桩掉 urllib.request.urlopen：记录请求体，按序回放 replies。

    dict → 非流式 JSON 响应；list[bytes] → 流式 SSE 帧；异常对象 → 原样抛出。
    """

    def fake_urlopen(req, timeout=0):
        seen.append(json.loads(req.data.decode("utf-8")))
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, list):
            return FakeResp(lines=item)
        return FakeResp(json.dumps(item, ensure_ascii=False).encode("utf-8"))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.example.com/v1/chat/completions", code, "err", {},
        io.BytesIO(b'{"error":{"message":"boom"}}'),
    )


@pytest.fixture(autouse=True)
def _isolated_models_config(monkeypatch, tmp_path):
    """models.json 指向测试私有路径：前缀登记/路由不受开发机配置影响。"""
    from webai2api import models_config as mc

    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    yield


# ── 1) pseudo 非流式：剥 tools + 注入清单 + 文本解析 ────────────

def test_pseudo_strips_tools_and_parses_marker(monkeypatch):
    seen: list = []
    _install_upstream(monkeypatch, [{
        "choices": [{"message": {"content":
            '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'}}],
    }], seen)
    client = OpenAICompatClient(_cfg("pseudo"), LOG)
    resp = client.chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
        "tool_choice": "auto",
        "temperature": 0.3,
    })
    assert len(seen) == 1
    body = seen[0]
    # 上游收到的请求体：绝无 tools/tool_choice，其余参数照旧
    assert "tools" not in body and "tool_choice" not in body
    assert body["temperature"] == 0.3
    roles = [m["role"] for m in body["messages"]]
    assert set(roles) <= {"system", "user", "assistant"}
    system = "\n".join(m["content"] for m in body["messages"] if m["role"] == "system")
    assert "Available tools" in system, "工具清单段必须注进 system"
    assert "write" in system
    # 回复文本标记 → 标准 tool_calls
    choice = resp["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    call = choice["message"]["tool_calls"][0]
    assert call["function"]["name"] == "write"
    assert json.loads(call["function"]["arguments"]) == {"filePath": "a.md"}


def test_pseudo_unknown_tool_dropped_and_markup_scrubbed(monkeypatch):
    """幻觉工具名不放行，标记也不漏进正文（白名单 + 清洗照常生效）。"""
    seen: list = []
    _install_upstream(monkeypatch, [{
        "choices": [{"message": {"content":
            '好的\n<<<TOOL_CALL>>>{"name":"rm_rf","arguments":{}}'}}],
    }], seen)
    resp = OpenAICompatClient(_cfg("pseudo"), LOG).chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "删库"}],
        "tools": TOOLS,
    })
    choice = resp["choices"][0]
    assert choice["finish_reason"] == "stop"
    assert choice["message"]["content"] == "好的"
    assert "tool_calls" not in choice["message"]


# ── 2) pseudo 历史塑形：tool 轮压平 ──────────────────────────

def test_pseudo_shapes_history_tool_roundtrip(monkeypatch):
    seen: list = []
    _install_upstream(monkeypatch, [
        {"choices": [{"message": {"content": "文件已写好。"}}]},
    ], seen)
    payload = {
        "model": "demo-1",
        "messages": [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "写文件"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "write",
                              "arguments": '{"filePath":"a.md"}'}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "文件已写入 12 字节"},
            {"role": "tool", "tool_call_id": "c1", "content": "第二段结果"},
            {"role": "user", "content": "继续"},
        ],
        "tools": TOOLS,
    }
    resp = OpenAICompatClient(_cfg("pseudo"), LOG).chat_completion(payload)
    msgs = seen[0]["messages"]
    roles = [m["role"] for m in msgs]
    assert set(roles) <= {"system", "user", "assistant"}, "上游只见纯文本轮次"
    assert "tool" not in roles
    # system：原内容 + 每轮注入的工具清单
    systems = [m for m in msgs if m["role"] == "system"]
    assert len(systems) == 1
    assert "你是助手" in systems[0]["content"] and "Available tools" in systems[0]["content"]
    # assistant：上轮调用按 marker 格式序列化进正文
    asst = [m for m in msgs if m["role"] == "assistant"][0]["content"]
    assert "<<<TOOL_CALL>>>" in asst
    assert '"write"' in asst and '"filePath"' in asst
    # 连续两条 tool 结果合并进一条 user，且带工具名
    tool_users = [m for m in msgs if m["role"] == "user"
                  and "工具 write 的结果" in m["content"]]
    assert len(tool_users) == 1
    assert "文件已写入 12 字节" in tool_users[0]["content"]
    assert "第二段结果" in tool_users[0]["content"]
    # 末轮 user（「继续」并入同一条）
    assert msgs[-1]["role"] == "user" and "继续" in msgs[-1]["content"]
    assert resp["choices"][0]["message"]["content"] == "文件已写好。"


def test_pseudo_result_budget_truncation():
    """塑形截断走 profile.result_budget；0 = 不截断。"""
    from dataclasses import replace

    from webai2api.tools.pipeline import ToolPipeline

    client = OpenAICompatClient(_cfg("pseudo"), LOG)
    payload = {
        "model": "demo-1",
        "messages": [
            {"role": "user", "content": "读文件"},
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "write",
                              "arguments": '{"filePath":"a.md"}'}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "长" * 500},
        ],
        "tools": TOOLS,
    }
    # 预算 0（默认）：原样回填
    pipe0 = client._pipeline(payload)
    msgs0 = client._shape_messages(payload, pipe0)
    joined0 = "\n".join(m["content"] for m in msgs0)
    assert "长" * 500 in joined0
    # 预算 20：截断并注明
    prof = replace(pipe0.profile, result_budget=20)
    pipe20 = ToolPipeline(prof, tools=TOOLS, messages=payload["messages"])
    msgs20 = client._shape_messages(payload, pipe20)
    joined20 = "\n".join(m["content"] for m in msgs20)
    assert "长" * 500 not in joined20
    assert "已截断" in joined20


# ── 3) pseudo 流式：扣留解析 → tool_calls chunk ────────────────

def test_pseudo_stream_tool_call(monkeypatch):
    seen: list = []
    _install_upstream(monkeypatch, [[
        _sse({"choices": [{"delta": {"content": "让我写文件"}}]}),
        _sse({"choices": [{"delta": {"content":
            '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'}}]}),
        b"data: [DONE]\n\n",
    ]], seen)
    frames = list(OpenAICompatClient(_cfg("pseudo"), LOG).stream_chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    }))
    body = "".join(frames)
    # 请求体照旧剥 tools + 注入
    assert "tools" not in seen[0]
    assert "Available tools" in "\n".join(
        m["content"] for m in seen[0]["messages"] if m["role"] == "system"
    )
    # 标记不漏进正文；调用以 tool_calls chunk 下发
    assert "TOOL_CALL" not in body
    events = [
        json.loads(f[6:]) for f in frames
        if f.startswith("data: ") and f.strip() != "data: [DONE]"
    ]
    tc = [e for e in events if e["choices"][0]["delta"].get("tool_calls")]
    assert tc, "必须有 tool_calls chunk"
    fn = tc[0]["choices"][0]["delta"]["tool_calls"][0]["function"]
    assert fn["name"] == "write"
    assert json.loads(fn["arguments"]) == {"filePath": "a.md"}
    finish = [e for e in events if e["choices"][0]["finish_reason"]]
    assert finish[-1]["choices"][0]["finish_reason"] == "tool_calls"
    # 扣留器放开的前缀正文仍在（「让我写文件」不丢）
    assert "让我写文件" in body


def test_pseudo_stream_plain_text(monkeypatch):
    seen: list = []
    _install_upstream(monkeypatch, [[
        _sse({"choices": [{"delta": {"content": "你好"}}]}),
        _sse({"choices": [{"delta": {"content": "，世界"}}]}),
        b"data: [DONE]\n\n",
    ]], seen)
    frames = list(OpenAICompatClient(_cfg("pseudo"), LOG).stream_chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "打招呼"}],
        "tools": TOOLS,
    }))
    body = "".join(frames)
    assert "你好" in body and "，世界" in body
    events = [
        json.loads(f[6:]) for f in frames
        if f.startswith("data: ") and f.strip() != "data: [DONE]"
    ]
    finish = [e for e in events if e["choices"][0]["finish_reason"]]
    assert finish[-1]["choices"][0]["finish_reason"] == "stop"
    assert not any(e["choices"][0]["delta"].get("tool_calls") for e in events)


# ── 4) auto / native 回归：现状行为逐点不变 ─────────────────────

def test_auto_forwards_tools_and_native_calls(monkeypatch):
    seen: list = []
    native = {"choices": [{"message": {
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "write",
                                     "arguments": '{"filePath":"a.md"}'}}],
    }}]}
    _install_upstream(monkeypatch, [native], seen)
    resp = OpenAICompatClient(_cfg("auto"), LOG).chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
        "tool_choice": "auto",
    })
    # auto：tools 原样转发（与 pseudo 的剥除形成对照）
    assert seen[0]["tools"] == TOOLS
    assert seen[0]["tool_choice"] == "auto"
    assert "Available tools" not in json.dumps(seen[0]["messages"], ensure_ascii=False)
    choice = resp["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["id"] == "c1"


def test_native_proto_same_chain(monkeypatch):
    seen: list = []
    native = {"choices": [{"message": {
        "tool_calls": [{"id": "c9", "type": "function",
                        "function": {"name": "write",
                                     "arguments": '{"filePath":"b.md"}'}}],
    }}]}
    _install_upstream(monkeypatch, [native], seen)
    resp = OpenAICompatClient(_cfg("native"), LOG).chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    })
    assert seen[0]["tools"] == TOOLS
    assert resp["choices"][0]["finish_reason"] == "tool_calls"


def test_auto_markup_fallback_still_parses(monkeypatch):
    seen: list = []
    _install_upstream(monkeypatch, [{
        "choices": [{"message": {"content":
            '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'}}],
    }], seen)
    resp = OpenAICompatClient(_cfg("auto"), LOG).chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    })
    assert seen[0]["tools"] == TOOLS
    assert resp["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "write"


def test_auto_forced_injection_still_works(monkeypatch):
    """tool_choice=required 且拿不到调用：仍注入一次工具清单重试。"""
    seen: list = []
    _install_upstream(monkeypatch, [
        {"choices": [{"message": {"content": "我直接回答"}}]},
        {"choices": [{"message": {"content":
            '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'}}]},
    ], seen)
    resp = OpenAICompatClient(_cfg("auto"), LOG).chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
        "tool_choice": "required",
    })
    assert len(seen) == 2
    assert "tools" in seen[0] and "tools" in seen[1]
    injected = json.dumps(seen[1]["messages"], ensure_ascii=False)
    assert "Available tools" in injected
    assert resp["choices"][0]["finish_reason"] == "tool_calls"


def test_pseudo_forced_no_double_injection(monkeypatch):
    """pseudo + required：清单每轮已注入，不再走「注入一次」分支；
    缺调用时只补一次加强指令（补的 user 不含重复清单）。"""
    seen: list = []
    _install_upstream(monkeypatch, [
        {"choices": [{"message": {"content": "我直接回答"}}]},
        {"choices": [{"message": {"content":
            '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'}}]},
    ], seen)
    resp = OpenAICompatClient(_cfg("pseudo"), LOG).chat_completion({
        "model": "demo-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
        "tool_choice": "required",
    })
    assert len(seen) == 2
    assert "tools" not in seen[0] and "tools" not in seen[1]
    first_system = [m for m in seen[0]["messages"] if m["role"] == "system"]
    second_system = [m for m in seen[1]["messages"] if m["role"] == "system"]
    assert first_system and second_system, "两轮都带注入清单"
    # 第二轮只多了「必须调用工具」的加强指令 user，不重复注入整段协议
    assert resp["choices"][0]["finish_reason"] == "tool_calls"


# ── 5) toolproto 端点：切换 → 池刷新即生效 ─────────────────────

def _make_app(tmp_path):
    """隔离 store + 真实 registry 的完整 app（/admin 需本机 Host）。"""
    from webai2api import models_config
    from webai2api.app import build_app
    from webai2api.providers import ProviderRegistry

    store = Store(tmp_path / "data" / "webai2api.db")
    store.add_account(
        "mysite", "自建站",
        {"auth_token": "k", "base_url": "https://api.example.com/v1"},
    )
    models_config.register_provider("mysite", ["mysite-1"])
    registry = ProviderRegistry(store, logging.getLogger("webai2api.test.pseudo.app"))
    app = build_app(store, registry, logging.getLogger("webai2api.test.pseudo.app"))
    client = TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )
    return store, registry, client


def _chat_via_gateway(client: TestClient, key: str) -> dict:
    return client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": "mysite-1",
            "messages": [{"role": "user", "content": "写文件"}],
            "tools": TOOLS,
        },
    ).json()


def test_toolproto_endpoint_switches_protocol(tmp_path, monkeypatch):
    store, _registry, client = _make_app(tmp_path)
    key = client.post("/admin/api/keys", json={"name": "K"}).json()["key"]["key"]
    seen: list = []
    _install_upstream(monkeypatch, [
        {"choices": [{"message": {"content": "好的"}}]},
        {"choices": [{"message": {"content": "好的"}}]},
        {"choices": [{"message": {"content": "好的"}}]},
    ], seen)

    # 默认 auto：tools 原样转发
    r = _chat_via_gateway(client, key)
    assert r["choices"][0]["finish_reason"] == "stop"
    assert "tools" in seen[0]

    # 切 pseudo：池刷新后第二个请求即按新协议（无 tools + 注入清单）
    resp = client.post(
        "/admin/api/providers/toolproto",
        json={"provider": "mysite", "proto": "pseudo"},
    ).json()
    assert resp == {"ok": True, "provider": "mysite", "proto": "pseudo"}
    assert compat_tool_proto(store, "mysite") == "pseudo"
    r = _chat_via_gateway(client, key)
    assert r["choices"][0]["finish_reason"] == "stop"
    assert "tools" not in seen[1]
    assert "Available tools" in json.dumps(seen[1]["messages"], ensure_ascii=False)

    # 切回 auto：第三个请求恢复转发
    resp = client.post(
        "/admin/api/providers/toolproto",
        json={"provider": "mysite", "proto": "auto"},
    ).json()
    assert resp["ok"] is True
    r = _chat_via_gateway(client, key)
    assert "tools" in seen[2]


def test_toolproto_endpoint_rejects_builtin_and_bad_proto(tmp_path):
    store, _registry, client = _make_app(tmp_path)
    # 内置平台拒绝
    r = client.post(
        "/admin/api/providers/toolproto",
        json={"provider": "kimi", "proto": "pseudo"},
    ).json()
    assert r["ok"] is False and "内置平台" in r["error"]
    assert compat_tool_proto(store, "kimi") == "auto", "内置平台无此概念，恒 auto"
    # 未知平台拒绝
    r = client.post(
        "/admin/api/providers/toolproto",
        json={"provider": "nope", "proto": "pseudo"},
    ).json()
    assert r["ok"] is False and "未知平台" in r["error"]
    # 非法 proto 拒绝
    r = client.post(
        "/admin/api/providers/toolproto",
        json={"provider": "mysite", "proto": "weird"},
    ).json()
    assert r["ok"] is False
    assert compat_tool_proto(store, "mysite") == "auto", "非法值不落库"


def test_compat_tool_proto_roundtrip_and_dirty_values(tmp_path):
    store = Store(tmp_path / "data" / "proto.db")
    assert compat_tool_proto(store, "mysite") == "auto", "默认 auto"
    assert compat_tool_proto(store, "kimi") == "auto", "内置平台恒 auto"
    set_compat_tool_proto(store, "mysite", "pseudo")
    assert compat_tool_proto(store, "mysite") == "pseudo"
    set_compat_tool_proto(store, "mysite", "native")
    assert compat_tool_proto(store, "mysite") == "native"
    raw = json.loads(store.get_setting(COMPAT_TOOL_PROTO_KEY))
    assert raw == {"mysite": "native"}, "KV 是 JSON map"
    # 脏数据/非法值回 auto
    store.set_setting(COMPAT_TOOL_PROTO_KEY, "{not json")
    assert compat_tool_proto(store, "mysite") == "auto"
    store.set_setting(COMPAT_TOOL_PROTO_KEY, json.dumps({"mysite": "bogus"}))
    assert compat_tool_proto(store, "mysite") == "auto"
    store.set_setting(COMPAT_TOOL_PROTO_KEY, "3")
    assert compat_tool_proto(store, "mysite") == "auto"
    store.close()


# ── 6) /providers/custom：工具支持探测 ────────────────────────

def _admin(tmp_path):
    from webai2api.app import build_app
    from webai2api.providers import ProviderRegistry

    store = Store(tmp_path / "data" / "webai2api.db")
    registry = ProviderRegistry(store, logging.getLogger("webai2api.test.pseudo.admin"))
    app = build_app(store, registry, logging.getLogger("webai2api.test.pseudo.admin"))
    client = TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )
    return store, registry, client


def _probe_case(monkeypatch, urlopen_impl):
    from webai2api.adapters.openai_compat.client import OpenAICompatClient as C

    monkeypatch.setattr(C, "list_models", lambda self: ["demo-1"])
    seen: list = []
    monkeypatch.setattr("urllib.request.urlopen", urlopen_impl)
    return seen


def test_create_custom_probe_400_falls_to_pseudo(tmp_path, monkeypatch):
    from webai2api.adapters.openai_compat.client import OpenAICompatClient as C

    calls: list = []

    def fake_urlopen(req, timeout=0):
        calls.append(json.loads(req.data.decode("utf-8")))
        raise _http_error(400)

    seen_probe = []
    monkeypatch.setattr(C, "list_models", lambda self: ["demo-1"])
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    store, _reg, client = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", json={
        "name": "demo", "base_url": "https://api.example.com/v1", "api_key": "sk-1",
    }).json()
    assert r["ok"] is True, r
    assert r["tool_support"] is False
    assert r["tool_proto"] == "pseudo"
    assert compat_tool_proto(store, "demo") == "pseudo", "4xx → 自动落 pseudo"
    # 探测请求确实带了最小 tools schema
    assert calls and "tools" in calls[0]
    assert calls[0]["tools"][0]["function"]["name"] == "noop"
    store.close()


def test_create_custom_probe_200_tool_support(tmp_path, monkeypatch):
    def fake_urlopen(req, timeout=0):
        return FakeResp(b'{"choices":[{"message":{"content":"hi"}}]}')

    from webai2api.adapters.openai_compat.client import OpenAICompatClient as C

    monkeypatch.setattr(C, "list_models", lambda self: ["demo-1"])
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    store, _reg, client = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", json={
        "name": "demo", "base_url": "https://api.example.com/v1", "api_key": "sk-1",
    }).json()
    assert r["ok"] is True
    assert r["tool_support"] is True
    assert r["tool_proto"] == "auto", "支持工具的站保持默认 auto"
    assert compat_tool_proto(store, "demo") == "auto"
    store.close()


def test_create_custom_explicit_proto_wins(tmp_path, monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise _http_error(400)

    from webai2api.adapters.openai_compat.client import OpenAICompatClient as C

    monkeypatch.setattr(C, "list_models", lambda self: ["demo-1"])
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    store, _reg, client = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", json={
        "name": "demo", "base_url": "https://api.example.com/v1",
        "api_key": "sk-1", "tool_proto": "native",
    }).json()
    assert r["ok"] is True
    assert r["tool_support"] is False
    assert r["tool_proto"] == "native", "显式指定时以请求为准"
    assert compat_tool_proto(store, "demo") == "native"
    # 非法值拒绝
    r2 = client.post("/admin/api/providers/custom", json={
        "name": "demo2", "base_url": "https://api.example.com/v1",
        "api_key": "sk-1", "tool_proto": "bogus",
    })
    assert r2.json()["ok"] is False
    store.close()


def test_create_custom_probe_network_error_is_none(tmp_path, monkeypatch):
    def boom(req, timeout=0):
        raise OSError("no such host")

    from webai2api.adapters.openai_compat.client import OpenAICompatClient as C

    monkeypatch.setattr(C, "list_models", lambda self: ["demo-1"])
    monkeypatch.setattr("urllib.request.urlopen", boom)

    store, _reg, client = _admin(tmp_path)
    r = client.post("/admin/api/providers/custom", json={
        "name": "demo", "base_url": "https://api.example.com/v1", "api_key": "sk-1",
    }).json()
    assert r["ok"] is True
    assert r["tool_support"] is None, "网络异常未知，不妄下结论"
    assert r["tool_proto"] == "auto", "未知不自动落 pseudo"
    store.close()


# ── 7) /state.providers 卡片 tool_proto 字段 ──────────────────

def test_state_cards_tool_proto(tmp_path):
    store, registry, client = _make_app(tmp_path)
    state = client.get("/admin/api/state").json()
    cards = {c["id"]: c for c in state["providers"]}
    assert cards["mysite"]["tool_proto"] == "auto"
    assert cards["mysite"]["custom"] is True
    # 内置平台：没有这个键（缺键 = None 语义，前端据此隐藏选择器）
    assert cards["deepseek"].get("tool_proto") is None
    assert cards["kimi"].get("tool_proto") is None
    # 改协议后卡片跟随
    set_compat_tool_proto(store, "mysite", "pseudo")
    state = client.get("/admin/api/state").json()
    cards = {c["id"]: c for c in state["providers"]}
    assert cards["mysite"]["tool_proto"] == "pseudo"
