"""ToolPipeline：注入 / 流式扣留 / 解析 / 结果回填。"""
from __future__ import annotations

import json
from dataclasses import replace

from webai2api.tools.pipeline import ToolPipeline
from webai2api.tools.profile import BUILTIN_PROFILES, ToolProfile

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

DSML_CALL = (
    "<|DSML|tool_calls>\n"
    '  <|DSML|invoke name="write">\n'
    '    <|DSML|parameter name="filePath"><![CDATA[a.md]]></|DSML|parameter>\n'
    "  </|DSML|invoke>\n"
    "</|DSML|tool_calls>"
)


def _pipe(provider: str = "x", **kw) -> ToolPipeline:
    # 未知平台走 default_profile 的安全默认：伪桥接 + marker + 会话注入
    profile = BUILTIN_PROFILES.get(provider) or ToolProfile(provider=provider)
    return ToolPipeline(profile, tools=TOOLS, **kw)


def test_tool_choice_none_bypasses_everything():
    p = _pipe(tool_choice="none")
    assert p.active is False

    prep = p.prepare()
    assert prep.system_section == ""
    assert p.feed("任意正文 { 花括号") == "任意正文 { 花括号"

    res = p.finish("任意正文 { 花括号")
    assert res.calls == []
    assert res.content == "任意正文 { 花括号"


def test_no_tools_bypasses():
    p = ToolPipeline(ToolProfile(provider="x"), tools=[])
    assert p.active is False
    assert p.prepare().system_section == ""


def test_first_turn_returns_system_section():
    p = _pipe(messages=[{"role": "user", "content": "你好"}])
    prep = p.prepare()
    assert "<<<TOOL_CALL>>>" in prep.system_section
    assert prep.turn_text == "你好"


def test_non_first_turn_returns_increment():
    msgs = [
        {"role": "user", "content": "写个文件"},
        {"role": "assistant", "content": "好的",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "write", "arguments": '{"filePath":"a.md"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "已写入"},
    ]
    # 有状态会话（kimi）：非首轮只发工具结果增量，不重复注入清单
    p = _pipe("kimi", messages=msgs)
    prep = p.prepare()
    assert prep.system_section == ""
    assert "已写入" in prep.turn_text


def test_parse_marker_call():
    p = _pipe()
    out = p.feed('<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}')
    assert "TOOL_CALL" not in out

    res = p.finish(p._full_text())
    assert len(res.calls) == 1
    assert res.calls[0]["function"]["name"] == "write"
    assert json.loads(res.calls[0]["function"]["arguments"])["filePath"] == "a.md"
    assert res.calls[0]["type"] == "function" and res.calls[0]["id"]
    assert res.content == ""


def test_hallucinated_tool_is_dropped():
    p = _pipe()
    p.feed('<<<TOOL_CALL>>>{"name":"rm_rf","arguments":{}}')
    assert p.finish(p._full_text()).calls == []


def test_arg_name_is_repaired():
    p = _pipe()
    p.feed('<<<TOOL_CALL>>>{"name":"write","arguments":{"path":"a.md"}}')
    args = json.loads(p.finish(p._full_text()).calls[0]["function"]["arguments"])
    assert args == {"filePath": "a.md"}


def test_half_marker_never_leaks():
    p = _pipe()
    assert "TOOL" not in p.feed("正文前")
    assert "TOOL" not in p.feed("<<<TOOL_CA")

    res = p.finish()
    assert "TOOL" not in res.content
    assert res.calls == []


def test_tool_result_increment_uses_profile_result_shape():
    msgs = [
        {"role": "user", "content": "写个文件"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "write", "arguments": '{"filePath":"a.md"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": ""},
    ]
    p = _pipe(messages=msgs)
    text = p.render_results()
    assert "（工具执行完成，无输出）" in text
    assert "call_1" in text or "write" in text


def test_dsml_result_shape():
    msgs = [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "write", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    p = _pipe("kimi", messages=msgs)
    text = p.render_results()
    assert "<|DSML|tool_result" in text and "ok" in text


def test_native_mode_uses_upstream_calls():
    p = _pipe("deepseek")
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "write", "arguments": '{"filePath":"a.md"}'}}]
    res = p.finish("", native_calls=calls)
    assert res.calls[0]["id"] == "c1"
    assert res.calls[0]["function"]["name"] == "write"


def test_native_mode_drops_unknown_tool():
    p = _pipe("deepseek")
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "exec_shell", "arguments": "{}"}}]
    assert p.finish("", native_calls=calls).calls == []


def test_request_scope_injects_every_turn():
    msgs = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
        {"role": "user", "content": "c"},
    ]
    # 无状态上游（inject_scope="request"）：每轮都要带工具清单
    stateless = replace(ToolProfile(provider="x"), inject_scope="request")
    assert "<<<TOOL_CALL>>>" in ToolPipeline(
        stateless, tools=TOOLS, messages=msgs
    ).prepare().system_section
    # 有状态网页会话（kimi）：只在首轮注入
    assert _pipe("kimi", messages=msgs).prepare().system_section == ""


def test_snapshot_stream_mode():
    from dataclasses import replace

    p = _pipe("kimi")
    p.profile = replace(p.profile, stream_mode="snapshot")
    long_text = "正文" + "内容" * 20

    # 快照口径：先扣住 opener 长度的尾巴，放行前面的安全前缀
    assert p.feed(long_text) == long_text[: len(long_text) - len("<|DSML|tool_calls>")]
    # 同一份快照重复喂：没有新增可放行内容
    assert p.feed(long_text) == ""

    res = p.finish(long_text)
    assert res.calls == [] and res.content == long_text

    # opener 出现后：前缀照常放行，调用收尾解析
    call = DSML_CALL
    out = p.feed(long_text + call)
    assert "DSML" not in out
    assert len(p.finish(p._full_text()).calls) == 1
