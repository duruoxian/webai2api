"""CanTrustAI 消息条数上限（2026-12-03 实测 400 "Too many messages"）。

上游硬限制单次最多 100 条消息。长 agent 会话（几十轮工具调用）压平后
仍会超限，适配器必须在发上游前折叠，同时保留 system、首轮任务与最近轮次。
"""
from __future__ import annotations

from webai2api.adapters.cantrust.client import (
    MAX_UPSTREAM_MESSAGES,
    CanTrustClient,
    _cap_messages,
)
from webai2api.adapters.cantrust.config import CanTrustConfig
from webai2api.tools.pipeline import ToolPipeline
from webai2api.tools.registry import get_profile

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


def _history(pairs: int) -> list[dict]:
    msgs: list[dict] = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "原始任务"},
    ]
    for i in range(pairs):
        msgs.append({"role": "assistant", "content": f"步骤 {i}"})
        msgs.append({"role": "user", "content": f"继续 {i}"})
    return msgs


def test_short_history_untouched():
    msgs = _history(3)
    assert _cap_messages(msgs) is msgs


def test_long_history_capped():
    msgs = _history(80)  # 1 system + 1 user + 160 轮
    out = _cap_messages(msgs)
    assert len(out) <= MAX_UPSTREAM_MESSAGES
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[1] == {"role": "user", "content": "原始任务"}
    assert out[-1] == msgs[-1]
    assert any("已省略" in str(m.get("content")) for m in out)


def test_multiple_systems_preserved():
    msgs = [{"role": "system", "content": f"S{i}"} for i in range(3)] + _history(60)[1:]
    out = _cap_messages(msgs)
    assert len(out) <= MAX_UPSTREAM_MESSAGES
    assert [m["content"] for m in out[:3]] == ["S0", "S1", "S2"]


def test_upstream_payload_never_exceeds_limit():
    """走完整 _upstream_payload（含工具注入与 nudge 追加）也不得超限。"""
    cfg = CanTrustConfig(api_key="test-key")
    client = CanTrustClient(cfg, logger=__import__("logging").getLogger("t"))
    payload = {
        "model": "ct-deepseek-v4.1-flash",
        "messages": _history(80),
        "tools": TOOLS,
        "tool_choice": "required",
    }
    pipe = ToolPipeline(get_profile("cantrust"), tools=TOOLS,
                        tool_choice="required", messages=payload["messages"])
    body = client._upstream_payload(
        payload, pipe, force_tools=True, extra_user="必须调用工具"
    )
    assert len(body["messages"]) <= MAX_UPSTREAM_MESSAGES
