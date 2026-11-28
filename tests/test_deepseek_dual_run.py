"""deepseek 原生内核与工具层的接缝。

deepseek 的 DSML 解析是 ``tool_bridge`` 的移植来源，也是最经实战验证的
一份。收编策略是「先包接缝、不改内部」：本文件钉住两件事——

1. profile 声明为 native；
2. 经过实战验证的解析器产出的 calls，穿过工具层的 native 过滤后名字与
   参数一个都不许变（未知工具仍按白名单丢弃）。

真正的解析合并（删掉重复实现）留到后续版本，届时这份测试就是回归基线。
"""
from __future__ import annotations

import json

from webai2api.adapters.deepseek.services import tool_calling
from webai2api.tools.pipeline import ToolPipeline
from webai2api.tools.registry import get_profile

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
        },
    },
}]

SENTINEL = (
    "<|tool_calls|>\n"
    '{"name": "write", "arguments": {"filePath": "a.md"}}\n'
    "<|/tool_calls|>"
)


def test_deepseek_profile_is_native():
    p = get_profile("deepseek")
    assert p.mode == "native" and p.format == "dsml"
    assert tool_calling.profile().mode == "native"


def test_native_filter_preserves_proven_parser_output():
    res = tool_calling.parse_tool_calls(SENTINEL, TOOLS)
    proven = [c.to_openai() for c in res.calls]
    assert proven, "deepseek 解析器没认出哨兵格式——先修测试输入再谈接缝"

    filtered = ToolPipeline(
        get_profile("deepseek"), tools=TOOLS
    ).finish("", native_calls=proven).calls

    assert len(filtered) == len(proven)
    for old, new in zip(proven, filtered):
        assert new["function"]["name"] == old["function"]["name"]
        assert json.loads(new["function"]["arguments"]) == json.loads(
            old["function"]["arguments"]
        )
        assert new["type"] == "function"


def test_native_filter_drops_unknown_tool():
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "exec_shell", "arguments": "{}"}}]
    assert ToolPipeline(
        get_profile("deepseek"), tools=TOOLS
    ).finish("", native_calls=calls).calls == []


def test_native_filter_normalizes_case_drift():
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "Write", "arguments": '{"filePath":"a.md"}'}}]
    got = ToolPipeline(
        get_profile("deepseek"), tools=TOOLS
    ).finish("", native_calls=calls).calls
    assert got[0]["function"]["name"] == "write"
