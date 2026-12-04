"""工具调用编排器：注入 → 扣留 → 解析 → 回填。

各站点客户端只保留传输与会话语义，工具相关的四步全部走这里。边界：

- pipeline 负责把内容**渲染成上游见过的形状**；
- 会话生命周期（谁是首轮、何时新建/复用上游会话）归客户端，用
  ``tool_bridge.is_first_turn`` / ``conv_fingerprint`` 判定后传入。
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

from ..adapters import tool_bridge
from .profile import ToolProfile
from .prompts import render_tools_prompt

_EMPTY_RESULT = "（工具执行完成，无输出）"


@dataclass
class Prepared:
    """本轮要发给上游的内容。"""

    system_section: str = ""
    turn_text: str = ""


@dataclass
class FinishResult:
    """解析结果：标准 tool_calls + 剥掉标记后的正文。"""

    calls: list = field(default_factory=list)
    content: str = ""
    # 必填参数缺失：非空表示这次调用不能直接执行，应带 retry_hint 重试一次
    incomplete: list = field(default_factory=list)
    retry_hint: str = ""


class ToolPipeline:
    def __init__(
        self,
        profile: ToolProfile,
        tools: list | None = None,
        tool_choice=None,
        messages: list | None = None,
        first_turn: bool | None = None,
    ) -> None:
        self.profile = profile
        self.tools = [t for t in (tools or []) if isinstance(t, dict)]
        self.tool_choice = tool_choice
        self.messages = [m for m in (messages or []) if isinstance(m, dict)]
        self._first_turn = (
            bool(first_turn)
            if first_turn is not None
            else tool_bridge.is_first_turn(self.messages)
        )
        self._buf = None
        self._text = ""

    # ── 状态 ──
    @property
    def active(self) -> bool:
        """是否需要注入与解析：没工具、或 tool_choice=none 时整层旁路。"""
        if not self.tools:
            return False
        tc = self.tool_choice
        if tc == "none":
            return False
        if isinstance(tc, dict) and tc.get("type") == "none":
            return False
        return True

    @property
    def first_turn(self) -> bool:
        return self._first_turn

    # ── 注入 ──
    def prepare(self) -> Prepared:
        if not self.active:
            return Prepared("", tool_bridge.increment_text(self.messages))
        if self._first_turn or self.profile.inject_scope == "request":
            # 无状态上游每次请求都要带完整清单；有状态会话只首轮注入
            return Prepared(
                render_tools_prompt(self.tools, self.profile),
                tool_bridge.increment_text(self.messages),
            )
        return Prepared("", self.render_results())

    # ── 流式扣留 ──
    def _openers(self) -> list[str]:
        acc = set(self.profile.accept or ())
        out: list[str] = []
        if "dsml" in acc:
            out.append(tool_bridge.DSML_TOOL_CALLS_OPEN)
        if "tag" in acc and self.profile.tag:
            out.append(f"<{self.profile.tag}>")
        if "marker" in acc and self.profile.marker:
            out.append(self.profile.marker)
        return out

    def _make_buffer(self):
        """按 profile 的格式与流口径造扣留器；无可识别 opener 时返回 None。"""
        openers = self._openers()
        if not openers:
            return None
        if self.profile.stream_mode == "snapshot":
            return tool_bridge.ToolStreamBuffer(openers)
        return tool_bridge.DeltaToolBuffer(openers)

    def feed(self, piece: str) -> str:
        """喂一段上游增量（或全文快照），返回可安全下发的正文。"""
        piece = piece or ""
        if not self.active:
            return piece
        if self._buf is None:
            self._buf = self._make_buffer()
            if self._buf is None:
                # 纯 JSON 形态没有可识别的起始标记，扣留器无从下手
                self._text += piece
                return piece
        out = (
            self._buf.feed(piece)
            if self.profile.stream_mode == "snapshot"
            else self._buf.feed_delta(piece)
        )
        self._text = self._buf.text
        return out

    def _full_text(self) -> str:
        return self._text

    # ── 解析 ──
    def finish(
        self,
        text: str | None = None,
        native_calls: list | None = None,
        *,
        require_marker: bool = False,
    ) -> FinishResult:
        raw = self._text if text is None else (text or "")
        if not self.active:
            return FinishResult([], raw)
        if self.profile.mode == "native" and native_calls:
            return self._result(self._filter_native(native_calls), raw.strip())
        return self._result(
            self._parse(raw, require_marker=require_marker), self._clean(raw)
        )

    def _result(self, calls: list, content: str) -> FinishResult:
        """包一层必填参数校验：残缺调用要能让调用方重试，而不是直接执行。"""
        res = FinishResult(calls, content)
        if calls:
            missing = tool_bridge.missing_required(calls, self.tools)
            if missing:
                res.incomplete = missing
                res.retry_hint = tool_bridge.incomplete_hint(missing)
        return res

    def _parse(self, text: str, *, require_marker: bool) -> list:
        acc = set(self.profile.accept or ())
        return tool_bridge.parse_tool_calls(
            text,
            self.tools,
            tag=self.profile.tag if "tag" in acc else None,
            marker=self.profile.marker if "marker" in acc else None,
            dsml="dsml" in acc,
            limit=max(1, int(self.profile.max_calls or 1)),
            require_marker=require_marker,
        )

    def _clean(self, text: str) -> str:
        acc = set(self.profile.accept or ())
        out = tool_bridge.strip_tool_markup(
            text,
            tag=self.profile.tag if "tag" in acc else None,
            marker=self.profile.marker if "marker" in acc else None,
            dsml="dsml" in acc,
        )
        if "tag" in acc and self.profile.tag:
            # 标签残片（`</tool_call>` 孤立闭合、`<tool_call>` 缺角括号）：
            # 负向环视防正文里的普通词被误删（千问原有护栏，泛化到所有 tag 平台）
            out = re.sub(
                rf"(?<![A-Za-z0-9])<?/?{re.escape(self.profile.tag)}\s*>", "", out
            )
        out = tool_bridge.scrub_marker_fragments(out)
        # 平台控制标记（</agent>、<|im_end|> 等）不能漏给客户端
        out = tool_bridge.scrub_control_tokens(out)
        return tool_bridge.strip_truncated_marker_tail(out, self._openers()).strip()

    def clean(self, text: str) -> str:
        """剥除标记，只与 profile 格式有关——工具清单为空时也可用。

        各适配器原来的 ``_strip_tool_block`` 全部收敛到这里：标记归一、精确
        剥除、残片清扫、半截尾巴四步顺序固定，不再由每个客户端各写一遍。
        """
        out = tool_bridge.normalize_tool_marker(text or "", self.profile.marker)
        return self._clean(out)

    def _filter_native(self, calls: list) -> list:
        """上游原生调用 → 标准形状：白名单、名字归一、arguments 转字符串。"""
        allowed = tool_bridge.tool_names(self.tools)
        limit = max(1, int(self.profile.max_calls or 1))
        out: list = []
        for c in calls or []:
            if not isinstance(c, dict):
                continue
            fn = c.get("function") or {}
            name = tool_bridge.resolve_tool_name(fn.get("name") or "", allowed)
            if not name:
                continue
            args = fn.get("arguments")
            if isinstance(args, (dict, list)):
                args = json.dumps(args, ensure_ascii=False)
            out.append(
                {
                    "id": c.get("id") or f"call_{uuid.uuid4().hex[:16]}",
                    "type": "function",
                    "function": {"name": name, "arguments": args or "{}"},
                }
            )
            if len(out) >= limit:
                return out
        return out

    # ── 回填 ──
    def render_results(self, messages: list | None = None) -> str:
        msgs = [
            m for m in (self.messages if messages is None else messages)
            if isinstance(m, dict)
        ]
        if self.profile.result == "plain":
            budget = int(self.profile.result_budget or 0)
            parts = [
                tool_bridge.budget_text(tool_bridge.text_of(m) or _EMPTY_RESULT, budget)
                for m in msgs if m.get("role") == "tool"
            ]
            return "\n\n".join(parts)
        return tool_bridge.increment_text(
            msgs,
            result_tag="tool_result",
            dsml=(self.profile.result == "dsml"),
            budget=int(self.profile.result_budget or 0),
        )


# ── 适配器便捷入口 ──────────────────────────────────────
# 各客户端原先各自持有 _tools_prompt / _inject_tools / _parse_tool_calls /
# _strip_tool_block 四套实现，现在统一收敛到这四个函数：客户端只传
# provider 名，格式知识全部由 profile 决定。
def inject_text(provider: str, tools: list) -> str:
    """该平台完整的工具指令文本；无可用工具时返回空串。"""
    from .registry import get_profile

    return render_tools_prompt(tools, get_profile(provider))


def parse_calls(
    provider: str, text: str, tools: list, *, require_marker: bool = False
) -> list:
    """从模型回复解析标准 tool_calls（白名单 + 参数校正）。"""
    from .registry import get_profile

    pipe = ToolPipeline(get_profile(provider), tools=tools)
    return pipe.finish(text, require_marker=require_marker).calls


def clean_text(provider: str, text: str) -> str:
    """剥掉工具标记后的正文（标记归一 → 精确剥除 → 残片清扫 → 半截尾巴）。"""
    from .registry import get_profile

    return ToolPipeline(get_profile(provider)).clean(text)


def result_budget(provider: str) -> int:
    """该平台的单条工具结果预算（字符，0=不限制）。

    客户端回填工具结果时把它传给 ``tool_bridge.increment_text`` /
    ``render_tool_result``，五家共用一份截断规则。
    """
    from .registry import get_profile

    return int(get_profile(provider).result_budget or 0)
