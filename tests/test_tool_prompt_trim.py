"""工具说明截断：agent 客户端的长篇工具文档不能整篇进提示词。"""
from __future__ import annotations

from webai2api.tools.prompts import (
    PARAM_DESC_LIMIT,
    TOOL_DESC_LIMIT,
    render_tool_lines,
)


def _tool(name: str, desc: str, params: dict | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": params or {},
                "required": list((params or {}).keys()),
            },
        },
    }


def test_long_tool_description_is_clipped() -> None:
    long_desc = "A" * (TOOL_DESC_LIMIT * 4)
    out = render_tool_lines([_tool("big", long_desc)], "verbose")
    line = out.splitlines()[0]
    assert line.startswith("- big: ")
    assert len(line) <= TOOL_DESC_LIMIT + len("- big: ") + 1
    assert line.endswith("…")
    assert "A" * (TOOL_DESC_LIMIT * 4) not in out


def test_short_description_kept_verbatim() -> None:
    out = render_tool_lines([_tool("small", "Say hi")], "verbose")
    assert "Say hi" in out


def test_parameter_description_is_clipped() -> None:
    long_param = "P" * (PARAM_DESC_LIMIT * 3)
    out = render_tool_lines(
        [_tool("t", "d", {"cmd": {"type": "string", "description": long_param}})],
        "verbose",
    )
    assert "参数 cmd (string)（必填）" in out
    assert "P" * (PARAM_DESC_LIMIT * 3) not in out


def test_json_style_clips_nested_descriptions() -> None:
    import json

    long_desc = "J" * (TOOL_DESC_LIMIT * 3)
    out = render_tool_lines(
        [_tool("q", long_desc, {"x": {"type": "string", "description": long_desc}})],
        "json",
    )
    parsed = json.loads(out)
    assert len(parsed["description"]) <= TOOL_DESC_LIMIT + 1
    assert len(parsed["parameters"]["properties"]["x"]["description"]) <= PARAM_DESC_LIMIT + 1


def test_deepseek_prompt_clips_tool_docs() -> None:
    from webai2api.adapters.deepseek.services import tool_calling

    long_desc = "D" * (tool_calling.TOOL_DESC_LIMIT * 4)
    prompt = tool_calling._build_tool_prompt_impl([_tool("deep", long_desc)], "auto")
    assert long_desc not in prompt
    assert "### deep" in prompt
