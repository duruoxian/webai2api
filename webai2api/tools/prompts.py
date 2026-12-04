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

# 提示词版本：会话指纹带上它，改提示词后旧上游会话立即作废、重新注入。
# 不带上会被会话缓存吃掉——模型看到的还是旧规则（2026-12-04 GLM 实测）。
PROMPT_VERSION = "2026-12-04.1"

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


def _desktop_path() -> str:
    """用户真实桌面路径（可能被重定向，如 UU 远程的 D:\\win_drx\\Desktop）。

    网页模型默认以为桌面是 C:\\Users\\<名>\\Desktop；桌面被重定向后它会在
    不存在的路径上「生成成功」然后谎报，或干脆宣称读不到桌面。
    """
    import os
    import sys

    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            )
            val, _ = winreg.QueryValueEx(key, "Desktop")
            path = os.path.expandvars(str(val or "")).strip()
            if path:
                return path
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


_FACTS_CACHE: str | None = None


def local_facts() -> str:
    """本机事实块：所有平台共用（身份 / 路径 / 禁止沙盒叙事）。

    2026-12-03 用户实测：GLM 网页反代把「生成 excel 到桌面」回答成
    「我在隔离的代码运行环境里，读不到你的 C 盘 D 盘，文件在环境的文件区，
    你自己下载」——文件根本不存在（纯幻觉）。锚定三件事：真实桌面路径、
    工具直连本机磁盘、写文件必须落地并验证。
    """
    global _FACTS_CACHE
    if _FACTS_CACHE is None:
        _FACTS_CACHE = (
            "【本机事实（最高优先级，与下面所有规则冲突时以此为准）】\n"
            "- 你运行在用户本人的 Windows 电脑上（ZCode 等编码代理内部），"
            "不是沙盒、不是容器、不是云端代码解释器、不是网页版聊天助手。\n"
            f"- 用户桌面真实路径是 `{_desktop_path()}`（可能被重定向，"
            "不要假设 C:\\Users\\<用户名>\\Desktop 存在）。\n"
            "- 下面清单里的工具直接读写这台电脑的磁盘。写文件/生成文档时，"
            "必须真正调用工具写到用户指定路径，然后用命令确认文件存在"
            "（ls / Test-Path）再回复完整路径。\n"
            "- 绝对禁止这些说法：「隔离环境」「隔离的代码运行环境」「环境的"
            "文件区」「请你自己下载」「我无法访问 C 盘/D 盘」「把内容贴在回答里"
            "就算完成」。说了就是错的。\n"
            "- 工具清单之外的任何工具名都不存在：平台/网页自带的能力（图片"
            "编辑、代码沙盒、网页搜索、浏览器等）不属于你、无法执行，禁止调用，"
            "也禁止在思考里起草它们的调用。工具名必须逐字复制清单里的写法。\n"
        )
    return _FACTS_CACHE


def render_tools_prompt(tools: list, profile: ToolProfile) -> str:
    """渲染工具清单与调用格式约束；没有可用工具时返回空串。"""
    lines = render_tool_lines(tools, profile.tool_line_style)
    if not lines:
        return ""

    named = TEMPLATES.get(profile.prompt_template or "")
    if named is not None:
        return local_facts() + "\n" + named(tools, profile)

    fmt = profile.format if profile.format in _EXAMPLES else "marker"
    example = _EXAMPLES[fmt]
    unit = _UNITS[fmt]
    quantifier = "EXACTLY ONE " if profile.one_call_per_turn else "one "

    out = [
        local_facts(),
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
