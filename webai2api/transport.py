"""站点接入契约（Transport）与新站点最小客户端。

接入一个新网站只需要三件事：

1. 实现 ``Transport`` 的三个必需方法：``login`` / ``ensure_session`` / ``send``；
2. （可选）实现 ``list_models``，框架自动登记该站模型与前缀；
3. 在 ``data/tool_profiles.json`` 里加一条 profile，或直接用安全默认值。

工具调用（清单注入 / 流式扣留 / 解析 / 多轮结果回填）由 ``tools`` 统一提供，
新站点**零实现**。

``GenericPseudoClient`` 只覆盖最常见形态：一次请求 = 一次 ``send``，站点按
顺序吐事件。站点若有断流自动续写、服务端原生 tool_calls、特殊鉴权刷新，
应当自己写客户端（参照 kimi / chatglm 的实现）——本类不是万能壳，这一点
写清楚比硬撑「万物皆可通用」更有用。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from logging import Logger
from typing import Iterator, Protocol, runtime_checkable

from .adapters import tool_bridge
from .tools.pipeline import ToolPipeline
from .tools.registry import get_profile

EVENT_TYPES = (
    "text",
    "reasoning",
    "native_tool_calls",
    "finish",
    "usage",
    "chunk",
    "keepalive",
    "error",
)


@dataclass
class Event:
    """站点 → 框架的归一事件。

    - ``text``：正文增量
    - ``reasoning``：思维链增量，不进正文
    - ``native_tool_calls``：仅 ``native_tools=True`` 的站点
    - ``finish``：本轮结束，``reason`` 可取 stop / length / error / cancelled
    - ``usage``：用量统计
    - ``chunk``：完整的 OpenAI chunk（供动态帧兼容透传）
    - ``keepalive``：SSE 注释心跳
    - ``error``：带内错误，详情放在 ``meta``
    """

    type: str
    delta: str = ""
    calls: list | None = None
    reason: str = ""
    usage: dict | None = None
    frame: dict | None = None
    meta: dict | None = None


def normalize_event(raw) -> Event | None:
    """把站点返回的 dict / Event 归一；未知类型返回 None（忽略而不是崩）。

    上游改版加了新事件类型时，旧框架应当降级运行，而不是整条链路 500。
    """
    if isinstance(raw, Event):
        return raw if raw.type in EVENT_TYPES else None
    if isinstance(raw, dict):
        t = str(raw.get("type") or "")
        if t not in EVENT_TYPES:
            return None
        calls = raw.get("calls")
        return Event(
            type=t,
            delta=str(raw.get("delta") or ""),
            calls=list(calls) if isinstance(calls, (list, tuple)) else None,
            reason=str(raw.get("reason") or ""),
            usage=dict(raw["usage"]) if isinstance(raw.get("usage"), dict) else None,
            frame=dict(raw["frame"]) if isinstance(raw.get("frame"), dict) else None,
            meta=dict(raw["meta"]) if isinstance(raw.get("meta"), dict) else None,
        )
    return None


@runtime_checkable
class Transport(Protocol):
    """一个网站的传输层。这是接入新站点唯一需要写代码的地方。"""

    provider: str
    native_tools: bool
    supports_image: bool

    def login(self, account: dict) -> dict:
        """校验/刷新凭证，返回更新后的 account（cookie / token / 过期时间）。"""

    def ensure_session(self, conv_key: str):
        """按会话指纹取或建上游会话。conv_key 由 tool_bridge.conv_fingerprint 生成。"""

    def send(self, session, text: str) -> Iterator[Event]:
        """向会话发一轮文本，产出归一事件流。"""


def _pseudo_emit_done() -> bool:
    """伪桥终端是否由适配器补 `[DONE]`：读取 ``wire.PSEUDO_PROFILE``。

    延迟导入避免 ``adapters.wire`` ↔ ``transport`` 的模块级循环。
    当前 ``PSEUDO_PROFILE.emit_done=False``：两类终止分支（tool_calls / 文本）都不写 ``[DONE]``，
    正常 EOF 的终止帧由网关按 A10-prime 统一补**恰好一次**（设计书 §5.4）。
    profile 是唯一开关：若改为 True，适配器收尾后补一条，网关观测到
    ``done_seen=1`` 后不再追加（仍恰好 1 条，不会重复）。
    """
    try:
        from .adapters.wire import PSEUDO_PROFILE
    except Exception:  # noqa: BLE001
        return False
    return bool(PSEUDO_PROFILE.emit_done)


def _usage(payload: dict, text: str) -> dict:
    """字符数估算用量（站点不返回 usage 时的兜底口径）。"""
    pt = max(1, len(json.dumps(payload.get("messages") or [], ensure_ascii=False)) // 3)
    ct = max(1, len(text or "") // 3)
    return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}


class GenericPseudoClient:
    """伪桥接站点最小客户端：Transport + profile 即可对外提供 OpenAI 接口。"""

    def __init__(self, transport: Transport, logger: Logger | None = None) -> None:
        self.transport = transport
        self.provider = str(getattr(transport, "provider", "") or "")
        self.native_tools = bool(getattr(transport, "native_tools", False))
        self.logger = logger
        probe = getattr(transport, "list_models", None)
        if callable(probe) and self.provider:
            # 站点自报模型：注册后自动进入 /v1/models 与 provider 路由
            from . import model_discovery

            model_discovery.register_transport(self.provider, probe)

    # ── 内部 ──
    def _pipeline(self, payload: dict) -> ToolPipeline:
        return ToolPipeline(
            get_profile(self.provider),
            tools=payload.get("tools") or [],
            tool_choice=payload.get("tool_choice"),
            messages=payload.get("messages") or [],
        )

    @staticmethod
    def _send_text(pipe: ToolPipeline) -> str:
        """首轮把系统段与用户文本一起发；后续轮只发增量。"""
        prep = pipe.prepare()
        if prep.system_section and prep.turn_text:
            return prep.system_section + "\n\n" + prep.turn_text
        return prep.system_section or prep.turn_text

    def _session(self, payload: dict):
        messages = payload.get("messages") or []
        conv_key = tool_bridge.conv_fingerprint(
            messages,
            str(payload.get("model") or ""),
            str(payload.get("user") or ""),
        )
        return self.transport.ensure_session(conv_key)

    def _run(self, payload: dict, pipe: ToolPipeline, *, extra_user: str = ""):
        """跑完一轮：返回 (正文, 思考, 原生调用)。"""
        text = reasoning = ""
        native: list = []
        send_text = self._send_text(pipe)
        if extra_user:
            send_text = (send_text + "\n\n" + extra_user) if send_text else extra_user
        for raw in self.transport.send(self._session(payload), send_text):
            ev = normalize_event(raw)
            if ev is None:
                continue
            if ev.type == "text":
                text += ev.delta
            elif ev.type == "reasoning":
                reasoning += ev.delta
            elif ev.type == "native_tool_calls":
                native.extend(ev.calls or [])
            elif ev.type == "finish":
                break
        return text, reasoning, native

    # ── OpenAI 接口面 ──
    def chat_completion(self, payload: dict) -> dict:
        pipe = self._pipeline(payload)
        model = payload.get("model") or ""
        text, _reasoning, native = self._run(payload, pipe)
        res = pipe.finish(text, native_calls=native)
        # 参数残缺自愈：模型漏必填项时带提示重发一轮（非流式才能安全重试）
        if res.retry_hint and pipe.profile.nudge == "strict":
            text2, _r2, native2 = self._run(payload, pipe, extra_user=res.retry_hint)
            res2 = pipe.finish(text2, native_calls=native2)
            if res2.calls:
                text, res = text2, res2
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"

        if res.calls:
            message = {"role": "assistant", "content": None, "tool_calls": res.calls}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": res.content or "（无内容）"}
            finish = "stop"
        return {
            "id": cid,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": _usage(payload, res.content or text),
        }
    # 流式入口：将文本/原生工具事件转换为 OpenAI SSE（保留历史证据锚点）。
    # 终止帧：pseudo profile emit_done=False → 两条终止分支（tool_calls / 文本）都不发 [DONE]，
    # 由网关 A10-prime 在正常 EOF 统一补恰好一次（见 _pseudo_emit_done）。
    def stream_chat_completion(self, payload: dict):
        pipe = self._pipeline(payload)
        model = payload.get("model") or ""
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

        def chunk(delta: dict, finish=None, usage=None) -> str:
            obj = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            if usage is not None:
                obj["usage"] = usage
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        yield chunk({"role": "assistant", "content": ""})

        text = ""
        native: list = []
        streamed = ""
        for raw in self.transport.send(self._session(payload), self._send_text(pipe)):
            ev = normalize_event(raw)
            if ev is None:
                continue
            if ev.type == "text":
                text += ev.delta
                piece = pipe.feed(ev.delta)
                if piece:
                    streamed += piece
                    yield chunk({"content": piece})
            elif ev.type == "native_tool_calls":
                native.extend(ev.calls or [])
            elif ev.type == "finish":
                break

        res = pipe.finish(text, native_calls=native)
        if res.calls:
            for c in res.calls:
                yield chunk({"tool_calls": [{
                    "index": 0, "id": c["id"], "type": "function",
                    "function": c["function"],
                }]})
            yield chunk({}, finish="tool_calls", usage=_usage(payload, text))
            if _pseudo_emit_done():
                yield "data: [DONE]\n\n"
            return

        # 扣留器没放行的尾巴（或无 opener 时的全文）一次性补齐
        tail = res.content[len(streamed):] if res.content.startswith(streamed) else res.content
        if tail:
            yield chunk({"content": tail})
        yield chunk({}, finish="stop", usage=_usage(payload, res.content))
        if _pseudo_emit_done():
            yield "data: [DONE]\n\n"
