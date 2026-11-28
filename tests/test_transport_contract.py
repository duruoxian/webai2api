"""Transport 契约：新站点只写三个方法，工具调用与模型暴露自动继承。"""
from __future__ import annotations

import json

import pytest

from webai2api import model_discovery, models_config
from webai2api.transport import GenericPseudoClient, normalize_event

TOOLS = [{
    "type": "function",
    "function": {
        "name": "write",
        "description": "写文件",
        "parameters": {
            "type": "object",
            "properties": {"filePath": {"type": "string"}},
        },
    },
}]

TOOLS_REQUIRED = [{
    "type": "function",
    "function": {
        "name": "write",
        "description": "写文件",
        "parameters": {
            "type": "object",
            "properties": {
                "filePath": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["filePath"],
        },
    },
}]

MARKER_REPLY = '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'


class FakeTransport:
    """文档里给新站点看的最小示例，同时也是本测试的被测对象。"""

    provider = "fakesite"
    native_tools = False
    supports_image = False

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.sent: list[str] = []

    def login(self, account: dict) -> dict:
        return dict(account)

    def ensure_session(self, conv_key: str):
        return {"conv": conv_key}

    def send(self, session, text: str):
        self.sent.append(text)
        yield {"type": "text", "delta": self.reply}
        yield {"type": "finish", "reason": "stop"}

    def list_models(self) -> list[str]:
        return ["fs-1", "fs-2"]


@pytest.fixture(autouse=True)
def _isolate_models(tmp_path, monkeypatch):
    """不让测试把 fakesite 写进真实的 data/models.json。"""
    monkeypatch.setattr(
        models_config, "config_path", lambda: tmp_path / "models.json"
    )


def _payload(**kw) -> dict:
    return {
        "model": "fs-1",
        "messages": [{"role": "user", "content": "把内容写进 a.md"}],
        "tools": TOOLS,
        **kw,
    }


def test_tool_call_round_trip():
    t = FakeTransport(MARKER_REPLY)
    resp = GenericPseudoClient(t).chat_completion(_payload())
    choice = resp["choices"][0]

    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "write"
    # 首轮把工具清单注入上游（新站点自己不用拼提示词）
    assert "<<<TOOL_CALL>>>" in t.sent[0]


def test_plain_text_round_trip():
    t = FakeTransport("好的，已经处理。")
    choice = GenericPseudoClient(t).chat_completion(_payload())["choices"][0]
    assert choice["finish_reason"] == "stop"
    assert "已经处理" in choice["message"]["content"]


def test_stream_emits_tool_call_frames():
    t = FakeTransport(MARKER_REPLY)
    frames = list(GenericPseudoClient(t).stream_chat_completion(_payload()))
    assert any('"tool_calls"' in f for f in frames)
    # 标记绝不能被当成正文漏给客户端
    assert not any("TOOL_CALL" in f for f in frames)


def test_stream_plain_text_is_delivered():
    t = FakeTransport("一段普通回答。")
    frames = list(GenericPseudoClient(t).stream_chat_completion(_payload()))
    body = "".join(frames)
    assert "一段普通回答" in body


def test_model_registration_from_transport():
    GenericPseudoClient(FakeTransport("x"))
    assert "fs-1" in model_discovery.discover("fakesite")
    assert models_config.provider_for("fs-2") == "fakesite"


def test_unknown_event_type_is_ignored():
    assert normalize_event({"type": "brand_new_thing", "delta": "x"}) is None
    assert normalize_event("garbage") is None
    assert normalize_event({"type": "text", "delta": "ok"}).delta == "ok"


class HealingTransport(FakeTransport):
    """第一轮漏必填参数，第二轮补齐——用来验证自愈重试。"""

    def __init__(self, replies: list[str]) -> None:
        super().__init__("")
        self.replies = list(replies)

    def send(self, session, text: str):
        self.sent.append(text)
        yield {"type": "text", "delta": self.replies.pop(0)}
        yield {"type": "finish", "reason": "stop"}


def test_incomplete_args_heal_on_retry():
    t = HealingTransport([
        '<<<TOOL_CALL>>>{"name":"write","arguments":{"content":"x"}}',
        '<<<TOOL_CALL>>>{"name":"write","arguments":'
        '{"filePath":"a.md","content":"x"}}',
    ])
    resp = GenericPseudoClient(t).chat_completion({
        "model": "fs-1",
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS_REQUIRED,
    })

    calls = resp["choices"][0]["message"]["tool_calls"]
    assert json.loads(calls[0]["function"]["arguments"])["filePath"] == "a.md"
    assert "缺少必填参数" in t.sent[1]
