"""跨 profile 一致性矩阵。

同一份 tools 清单、同一组模型输出形态，四个伪桥接 profile 必须给出
一致结论：能认的格式都认出同名同参调用，认不出的既不留调用也不留标记。

这是以后接新站点时的护栏——新站点只要声明 profile，就不该在常见畸形
输出上表现得更差。
"""
from __future__ import annotations

import json

import pytest

from webai2api.tools.pipeline import ToolPipeline
from webai2api.tools.profile import BUILTIN_PROFILES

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

PSEUDO = ["kimi", "chatglm", "qwen", "cantrust"]

MARKER_OK = '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'
BARE_JSON = '{"name":"write","arguments":{"filePath":"a.md"}}'
TAG_OK = '<tool_call>{"name":"write","arguments":{"filePath":"a.md"}}</tool_call>'
DSML_OK = (
    "<|DSML|tool_calls>\n"
    '  <|DSML|invoke name="write">\n'
    '    <|DSML|parameter name="filePath"><![CDATA[a.md]]></|DSML|parameter>\n'
    "  </|DSML|invoke>\n"
    "</|DSML|tool_calls>"
)
HALF = "正文前<<<TOOL_CA"
EMPTY = ""


def _run(provider: str, payload: str):
    pipe = ToolPipeline(BUILTIN_PROFILES[provider], tools=TOOLS)
    pipe.feed(payload)
    return pipe.finish(pipe._full_text())


def _assert_one_call(res):
    assert len(res.calls) == 1
    fn = res.calls[0]["function"]
    assert fn["name"] == "write"
    assert json.loads(fn["arguments"])["filePath"] == "a.md"
    assert res.calls[0]["type"] == "function" and res.calls[0]["id"]


@pytest.mark.parametrize("provider", PSEUDO)
@pytest.mark.parametrize("payload", [MARKER_OK, BARE_JSON])
def test_common_formats_all_providers(provider, payload):
    res = _run(provider, payload)
    _assert_one_call(res)
    assert "<<<TOOL_CALL>>>" not in res.content


@pytest.mark.parametrize("provider", ["kimi", "chatglm"])
def test_dsml_only_where_declared(provider):
    res = _run(provider, DSML_OK)
    _assert_one_call(res)
    assert "<|DSML|" not in res.content


def test_tag_only_on_qwen():
    res = _run("qwen", TAG_OK)
    _assert_one_call(res)
    assert "<tool_call>" not in res.content


@pytest.mark.parametrize("provider", PSEUDO)
def test_half_marker_never_parses_or_leaks(provider):
    res = _run(provider, HALF)
    assert res.calls == []
    assert "TOOL" not in res.content


@pytest.mark.parametrize("provider", PSEUDO)
def test_empty_output(provider):
    res = _run(provider, EMPTY)
    assert res.calls == [] and res.content == ""
