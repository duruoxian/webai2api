"""工具层声明式配置（ToolProfile）。

把「注入哪种格式 / 解析接受哪些格式 / 工具结果回填什么形状」从各适配器里
抽出来，一个 provider 一份。代码内置 4 份，``data/tool_profiles.json`` 可
覆盖字段或新增平台。

两个关键设计：

- ``format`` 与 ``accept`` 分离。注入只给一种格式（模型照抄更稳），解析则
  接受多种（模型写歪了也不丢调用）。``accept`` 是 ``tool_bridge`` 四级兜底
  的显式化。
- 任何字段非法都不该让工具层整体失效：``validate_profile`` 返回 ``None``，
  调用方回退内置 profile 并记 error，而不是抛异常把请求打挂。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

Mode = Literal["pseudo", "native"]
Format = Literal["dsml", "tag", "marker", "json"]
ResultShape = Literal["tag", "dsml", "plain"]
StreamMode = Literal["delta", "snapshot"]

_VALID_MODES = ("pseudo", "native")
_VALID_FORMATS = ("dsml", "tag", "marker", "json")
_VALID_RESULTS = ("tag", "dsml", "plain")
_VALID_STREAMS = ("delta", "snapshot")
_VALID_SCOPES = ("session", "request")
_VALID_NUDGES = ("strict", "none")
_VALID_CHOICES = ("full", "none_only", "ignore")
_VALID_STYLES = ("compact", "verbose", "json")


@dataclass(frozen=True)
class ToolProfile:
    """一个 provider 的工具行为声明。

    ``mode="native"`` 表示上游自己产出 tool_calls（如智谱服务端 part、
    deepseek 的 DSML 内核），本层只做白名单与归一；``pseudo`` 才走注入 +
    文本解析的桥接链路。
    """

    provider: str
    mode: str = "pseudo"
    format: str = "marker"
    marker: str = "<<<TOOL_CALL>>>"
    tag: str = "tool_call"
    accept: tuple[str, ...] = ("dsml", "tag", "marker", "json")
    result: str = "tag"
    stream_mode: str = "delta"
    # 注入范围：session=有状态网页会话，只在首轮注入（会话记得）；
    # request=无状态 OpenAI 兼容上游，每次请求都得带上完整清单。
    inject_scope: str = "session"
    max_calls: int = 1
    # 单条工具结果回填预算（字符）。0=不限制；超限按头尾保留 + 省略说明截断。
    # 网页会话上下文有限，大文件/长 diff 不截断会把后续轮次挤爆。
    result_budget: int = 0
    one_call_per_turn: bool = True
    nudge: str = "strict"
    tool_choice_support: str = "full"
    reasoning_guard: bool = True
    # 工具清单写法：compact / verbose / json（见 prompts.render_tool_lines）
    tool_line_style: str = "compact"
    # 非空时指向 prompts.TEMPLATES 里的具名模板（适配器导入时注册）。
    prompt_template: str = ""


# 内置 4 份：accept 按各客户端**当前实际**的解析参数对齐，保证迁移不改变
# 「哪些格式会被认」——想放宽是新版本的决定，不该混在重构里悄悄发生。
BUILTIN_PROFILES: dict[str, ToolProfile] = {
    "deepseek": ToolProfile(
        provider="deepseek", mode="native", format="dsml",
        accept=("dsml",), result="dsml", result_budget=16000,
    ),
    "chatglm": ToolProfile(
        # 智谱原生工具协议是 DSML：参数走 CDATA，命令里的引号/换行不用转义。
        # 旧 marker 协议保留在 accept 里兜历史会话（2026-12-04 切主协议）。
        provider="chatglm", format="dsml", result="tag",
        accept=("dsml", "marker", "json"), result_budget=12000,
        tool_line_style="verbose", prompt_template="glm_dsml",
    ),
    "kimi": ToolProfile(
        provider="kimi", format="dsml", result="dsml",
        accept=("dsml", "marker", "json"), result_budget=12000,
        tool_line_style="verbose", prompt_template="kimi_dsml",
    ),
    "qwen": ToolProfile(
        provider="qwen", format="tag", result="tag",
        accept=("tag", "marker", "json"), result_budget=12000,
        tool_line_style="json", prompt_template="qwen_hermes",
    ),
    "yuanbao": ToolProfile(
        provider="yuanbao", format="tag", result="tag",
        accept=("tag", "marker", "json"), result_budget=12000,
        tool_line_style="compact",
    ),
}


def default_profile(provider: str) -> ToolProfile:
    """未知平台的安全默认：伪桥接 + 行内标记 + 一次一调用。

    新站点什么都没配也能跑起来——这是「接入新网站成本低」的兜底值。
    """
    return BUILTIN_PROFILES.get(provider) or ToolProfile(provider=provider)


def validate_profile(provider: str, raw: dict) -> ToolProfile | None:
    """校验一份覆盖配置；非法返回 None（调用方沿用内置）。

    只做类型/取值范围校验，不做语义推断：写错的字段宁可整条丢弃，也不
    猜用户想表达什么——猜错的表现是工具调用静默失效，比报错难查得多。
    """
    if not isinstance(raw, dict):
        return None
    base = default_profile(str(provider))
    changes: dict = {}

    if "mode" in raw:
        v = str(raw["mode"]).strip().lower()
        if v not in _VALID_MODES:
            return None
        changes["mode"] = v

    if "format" in raw:
        v = str(raw["format"]).strip().lower()
        if v not in _VALID_FORMATS:
            return None
        changes["format"] = v

    if "result" in raw:
        v = str(raw["result"]).strip().lower()
        if v not in _VALID_RESULTS:
            return None
        changes["result"] = v

    if "stream_mode" in raw:
        v = str(raw["stream_mode"]).strip().lower()
        if v not in _VALID_STREAMS:
            return None
        changes["stream_mode"] = v

    if "inject_scope" in raw:
        v = str(raw["inject_scope"]).strip().lower()
        if v not in _VALID_SCOPES:
            return None
        changes["inject_scope"] = v

    if "nudge" in raw:
        v = str(raw["nudge"]).strip().lower()
        if v not in _VALID_NUDGES:
            return None
        changes["nudge"] = v

    if "tool_choice_support" in raw:
        v = str(raw["tool_choice_support"]).strip().lower()
        if v not in _VALID_CHOICES:
            return None
        changes["tool_choice_support"] = v

    if "tool_line_style" in raw:
        v = str(raw["tool_line_style"]).strip().lower()
        if v not in _VALID_STYLES:
            return None
        changes["tool_line_style"] = v

    for key in ("marker", "tag", "prompt_template"):
        if key in raw:
            v = raw[key]
            if not isinstance(v, str):
                return None
            if key != "prompt_template" and not v.strip():
                return None
            changes[key] = v

    if "accept" in raw:
        v = raw["accept"]
        if not isinstance(v, (list, tuple)) or not v:
            return None
        out: list[str] = []
        for item in v:
            s = str(item).strip().lower()
            if s not in _VALID_FORMATS:
                return None
            if s not in out:
                out.append(s)
        changes["accept"] = tuple(out)

    if "max_calls" in raw:
        v = raw["max_calls"]
        # bool 是 int 子类：True/False 不该被当成 1/0 接受
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            return None
        changes["max_calls"] = v

    if "result_budget" in raw:
        v = raw["result_budget"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return None
        changes["result_budget"] = v

    for key in ("one_call_per_turn", "reasoning_guard"):
        if key in raw:
            if not isinstance(raw[key], bool):
                return None
            changes[key] = raw[key]

    return replace(base, **changes)
