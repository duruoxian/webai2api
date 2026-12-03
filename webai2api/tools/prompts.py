"""工具清单注入文本。

两条渲染路径：

- **通用模板**：按 ``profile.format`` 生成（marker / tag / dsml / json），新站点
  什么都不配就能用。
- **具名模板**：适配器在导入时调 ``register_template`` 注册平台专属指令文本
  （身份约束、禁用沙箱路径、编辑文件规则这类平台知识）。提示词仍留在各自
  适配器里就近维护，注入机制统一走本模块——与 ``model_discovery`` 的注册器
  同风格，也避免了 prompts ←→ client 的循环导入。

工具行有四种写法（``profile.tool_line_style``），按平台训练格式选：

- ``compact``：``- name(arg:type): desc``（cantrust / 通用）
- ``verbose``：``- name: desc`` + 缩进参数行（kimi / 智谱）
- ``json``：每行一个原始 JSON schema（千问，Qwen-Agent 官方模板同款）
"""
from __future__ import annotations

import json
from typing import Callable

from .profile import ToolProfile

_MARKER_EXAMPLE = '<<<TOOL_CALL>>>{"name":"tool_name","arguments":{"param":"value"}}'
_TAG_EXAMPLE = '<tool_call>{"name":"tool_name","arguments":{"param":"value"}}</tool_call>'
_JSON_EXAMPLE = '{"name":"tool_name","arguments":{"param":"value"}}'
_DSML_EXAMPLE = (
    "<|DSML|tool_calls>\n"
    '  <|DSML|invoke name="tool_name">\n'
    '    <|DSML|parameter name="param"><![CDATA[value]]></|DSML|parameter>\n'
    "  </|DSML|invoke>\n"
    "</|DSML|tool_calls>"
)

_EXAMPLES = {
    "marker": _MARKER_EXAMPLE,
    "tag": _TAG_EXAMPLE,
    "json": _JSON_EXAMPLE,
    "dsml": _DSML_EXAMPLE,
}

_UNITS = {
    "marker": "line",
    "tag": "block",
    "json": "JSON object",
    "dsml": "DSML block",
}

_ONLY_RULES = {
    "marker": "- Output only the tool call line, no explanation before or after.",
    "tag": "- Output only the tool call block, no explanation before or after.",
    "json": "- Output only the JSON object, no explanation before or after.",
    "dsml": "- Output only the DSML block, no explanation before or after.",
}

# 具名模板：key 由 profile.prompt_template 引用，适配器导入时注册。
TEMPLATES: dict[str, Callable[[list, ToolProfile], str]] = {}

# 工具说明截断阈值。agent 客户端（ZCode/OpenCode 等）的 tools description
# 里带着整篇使用文档（几百行 markdown：When to use / Examples / Git 规则…），
# 全量转给网页模型每轮白烧两三万 token——2026-12-03 用户实测一条「你好」
# 的提示词达 36k token。保留用途首段 + 参数清单足够模型选择与调用；深层
# 文档模型本来也用不上。
TOOL_DESC_LIMIT = 250
PARAM_DESC_LIMIT = 100


def _clip(text: object, limit: int) -> str:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    return s[:limit].rstrip() + "…"


def register_template(name: str, fn: Callable[[list, ToolProfile], str]) -> None:
    TEMPLATES[str(name)] = fn


def render_tool_lines(tools: list, style: str = "compact") -> str:
    """把 OpenAI tools 定义渲染成模型可读的清单文本。"""
    rows: list[str] = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = fn.get("name") or ""
        if not name:
            continue
        desc = fn.get("description") or ""
        params = fn.get("parameters") or {}
        props = (params.get("properties") or {}) if isinstance(params, dict) else {}
        req = set(params.get("required") or []) if isinstance(params, dict) else set()

        if style == "json":
            # 千问：每行一个完整 schema，和 Qwen-Agent 官方 <tools> 段一致；
            # 描述同样要截断，否则整篇工具文档原样进提示词。
            slim = dict(fn)
            slim["description"] = _clip(fn.get("description"), TOOL_DESC_LIMIT)
            params = fn.get("parameters")
            if isinstance(params, dict):
                props = params.get("properties")
                if isinstance(props, dict):
                    props = {
                        k: (
                            {
                                **v,
                                "description": _clip(
                                    v.get("description"), PARAM_DESC_LIMIT
                                ),
                            }
                            if isinstance(v, dict)
                            else v
                        )
                        for k, v in props.items()
                    }
                    slim["parameters"] = {**params, "properties": props}
            rows.append(json.dumps(slim, ensure_ascii=False))
            continue

        if style == "verbose":
            rows.append(f"- {name}: {_clip(desc, TOOL_DESC_LIMIT)}")
            for k, v in props.items():
                spec = v if isinstance(v, dict) else {}
                typ = spec.get("type", "string")
                mark = "（必填）" if k in req else ""
                rows.append(
                    f"    参数 {k} ({typ}){mark}: "
                    f"{_clip(spec.get('description'), PARAM_DESC_LIMIT)}"
                )
            continue

        args = ", ".join(
            f"{k}:{v.get('type', 'string')}"
            for k, v in props.items() if isinstance(v, dict)
        )
        rows.append(f"- {name}({args}): {_clip(desc, TOOL_DESC_LIMIT)}")
    return "\n".join(rows)


def render_tools_prompt(tools: list, profile: ToolProfile) -> str:
    """渲染工具清单与调用格式约束；没有可用工具时返回空串。"""
    lines = render_tool_lines(tools, profile.tool_line_style)
    if not lines:
        return ""

    named = TEMPLATES.get(profile.prompt_template or "")
    if named is not None:
        return named(tools, profile)

    fmt = profile.format if profile.format in _EXAMPLES else "marker"
    example = _EXAMPLES[fmt]
    unit = _UNITS[fmt]
    quantifier = "EXACTLY ONE " if profile.one_call_per_turn else "one "

    out = [
        f"You have access to tools. To call a tool, output {quantifier}{unit} "
        "in this format and nothing else:",
        example,
        "Rules:",
        _ONLY_RULES[fmt],
    ]
    if fmt == "dsml":
        out.append("- Strings go inside CDATA; do not escape quotes or newlines.")
    out += [
        "- Use only the tool names and parameters defined below.",
        "- If you don't need a tool, answer normally as plain text.",
        "",
        "Available tools:",
        lines,
    ]
    return "\n".join(out)
