"""工具清单注入文本：四种格式各自的示例与规则。"""
from __future__ import annotations

from dataclasses import replace

from webai2api.tools.profile import BUILTIN_PROFILES
from webai2api.tools.prompts import local_facts, render_tools_prompt

TOOLS = [{
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "读文件",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        },
    },
}]


def test_marker_profile_contains_exact_example():
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["cantrust"])
    assert '<<<TOOL_CALL>>>{"name":"tool_name","arguments":{"param":"value"}}' in out
    assert "read_file(path:string): 读文件" in out


def test_tag_profile_uses_hermes_tags():
    """未注册平台模板时的通用 tag 模板（新站点默认走这条）。"""
    p = replace(
        BUILTIN_PROFILES["qwen"], prompt_template="", tool_line_style="compact"
    )
    out = render_tools_prompt(TOOLS, p)
    assert "<tool_call>" in out and "</tool_call>" in out
    assert "read_file(path:string): 读文件" in out


def test_qwen_registered_template_uses_json_schema_lines():
    """qwen 适配器导入后注册平台模板：清单是每行原始 JSON schema。"""
    from webai2api.adapters.qwen import client as _qwen_client  # noqa: F401
    from webai2api.tools.prompts import TEMPLATES

    assert "qwen_hermes" in TEMPLATES
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["qwen"])
    assert "<tool_call>" in out and "<tool_response>" in out
    assert '"name": "read_file"' in out


def test_dsml_profile_has_cdata_example():
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["kimi"])
    assert "<|DSML|tool_calls>" in out and "<![CDATA[" in out


def test_one_call_per_turn_rule_toggle():
    p = replace(BUILTIN_PROFILES["cantrust"], one_call_per_turn=False)
    assert "EXACTLY ONE" not in render_tools_prompt(TOOLS, p)


def test_empty_tools_returns_empty_string():
    assert render_tools_prompt([], BUILTIN_PROFILES["kimi"]) == ""
    assert render_tools_prompt([{"type": "function", "function": {}}],
                               BUILTIN_PROFILES["kimi"]) == ""


def test_cantrust_prompt_matches_legacy_text():
    """迁移等价性：本机事实块之后，其余与迁移前客户端手写提示词一字不差。"""
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["cantrust"])
    expected = (
        "You have access to tools. To call a tool, output EXACTLY ONE line "
        "in this format and nothing else:\n"
        '<<<TOOL_CALL>>>{"name":"tool_name","arguments":{"param":"value"}}\n'
        "Rules:\n"
        "- Output only the tool call line, no explanation before or after.\n"
        "- Use only the tool names and parameters defined below.\n"
        "- If you don't need a tool, answer normally as plain text.\n"
        "\n"
        "Available tools:\n"
        "- read_file(path:string): 读文件"
    )
    assert out == local_facts() + "\n" + expected


def test_local_facts_bans_sandbox_narrative():
    """2026-12-03 用户实测：模型谎称「隔离代码运行环境 / 读不到 C 盘 D 盘」。"""
    facts = local_facts()
    assert "本机事实" in facts
    assert "桌面真实路径" in facts
    for banned in ["隔离环境", "环境的文件区", "请你自己下载", "无法访问 C 盘/D 盘"]:
        assert banned in facts, f"必须点名禁止「{banned}」"
    # 所有平台（具名模板 + 通用模板）都必须带上
    for prov in ("chatglm", "kimi", "qwen", "cantrust", "deepseek"):
        out = render_tools_prompt(TOOLS, BUILTIN_PROFILES[prov])
        if out:
            assert "本机事实" in out, f"{prov} 缺少本机事实块"
