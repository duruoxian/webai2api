"""参数自愈在四个客户端上的接线验证。

不碰真实上游：用 ``__new__`` 造一个只剩 logger 的实例，把 ``_stream_events``
换成脚本化假流，验证「hint 被原样塞进重试上下文 + 重试结果被采纳」。

这条链路是四家各自手写重发逻辑的接缝，断在这里就是静默不生效，所以单独钉住。
"""
from __future__ import annotations

import logging

TOOLS = [{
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

HINT = "上一次的工具调用参数不完整：write 缺少必填参数：filePath"


def _bare(cls):
    obj = cls.__new__(cls)
    obj.logger = logging.getLogger("test")
    return obj


def test_kimi_forced_retry_accepts_hint():
    from webai2api.adapters.kimi.client import KimiWebClient

    c = _bare(KimiWebClient)
    seen: dict = {}

    def fake_events(payload):
        seen["messages"] = payload["messages"]
        yield {
            "text": '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}',
            "reasoning": "",
        }

    c._stream_events = fake_events
    _t, _r, calls = c._forced_retry(
        {"messages": [{"role": "user", "content": "写文件"}]}, TOOLS, hint=HINT
    )
    assert seen["messages"][-1] == {"role": "user", "content": HINT}
    assert calls[0]["function"]["name"] == "write"


def test_qwen_forced_retry_accepts_hint():
    from webai2api.adapters.qwen.client import QwenWebClient

    c = _bare(QwenWebClient)
    seen: dict = {}

    def fake_events(payload):
        seen["messages"] = payload["messages"]
        yield {
            "text": '<tool_call>{"name":"write","arguments":{"filePath":"a.md"}}</tool_call>',
            "reasoning": "",
        }

    c._stream_events = fake_events
    _t, _r, calls = c._forced_retry(
        {"messages": [{"role": "user", "content": "写文件"}]}, TOOLS, hint=HINT
    )
    assert seen["messages"][-1] == {"role": "user", "content": HINT}
    assert calls[0]["function"]["name"] == "write"


def test_glm_forced_retry_accepts_hint():
    from webai2api.adapters.chatglm.client import ChatGlmWebClient

    c = _bare(ChatGlmWebClient)
    seen: dict = {}

    def fake_events(payload):
        seen["messages"] = payload["messages"]
        yield {
            "text": "",
            "reasoning": "",
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {"name": "write", "arguments": '{"filePath":"a.md"}'},
            }],
        }

    c._stream_events = fake_events
    _t, _r, calls = c._forced_retry(
        {"messages": [{"role": "user", "content": "写文件"}]}, TOOLS, hint=HINT
    )
    assert seen["messages"][-1] == {"role": "user", "content": HINT}
    assert calls[0]["function"]["name"] == "write"


def test_deepseek_incomplete_args_trigger_retry():
    """deepseek 走 native：自愈在 chat_completion 里内联，不走 _forced_retry。"""
    from webai2api.adapters.deepseek.services.deepseek_client import DeepSeekWebClient

    c = _bare(DeepSeekWebClient)
    sent: list = []

    def fake_impl(payload, resolved, completion_id):
        sent.append(payload)
        if len(sent) == 1:
            args = '{"content":"x"}'  # 缺 filePath
            cid = "c1"
        else:
            args = '{"filePath":"a.md","content":"x"}'
            cid = "c2"
        return {"choices": [{"message": {"tool_calls": [{
            "id": cid, "type": "function",
            "function": {"name": "write", "arguments": args},
        }]}}]}

    c._chat_completion_impl = fake_impl
    c._resolve_conversation = lambda payload: {}

    resp = c.chat_completion({
        "messages": [{"role": "user", "content": "写文件"}],
        "tools": TOOLS,
    })

    assert len(sent) == 2
    assert "缺少必填参数" in sent[1]["messages"][-1]["content"]
    got = resp["choices"][0]["message"]["tool_calls"][0]
    assert got["id"] == "c2"
