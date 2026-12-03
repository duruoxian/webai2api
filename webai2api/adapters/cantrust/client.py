"""CanTrustAI 客户端（伪工具调用桥接）。

上游是标准 OpenAI 兼容 API，但有硬限制：拒绝空 content、拒绝 role=tool、
不真正产出 tool_calls。本客户端把 agent 协议压平成纯文本对话：

1. 工具清单与调用格式由统一工具层（``tools.pipeline``）注入；
2. 客户端历史里的 assistant.tool_calls / role=tool 全部渲染成文本轮次，
   避免空 content 触发上游 400；
3. 上游输出经工具层解析成标准 tool_calls；
4. tool_choice=required 时若首轮没调用，追加 nudge 重试一次。

与网页版平台的关键差异：上游无状态，**每轮请求都要重新注入工具清单**
（profile 的 ``inject_scope="request"``），不能只在首轮注入。
"""
from __future__ import annotations

import json
import time
import uuid
from logging import Logger

from .. import tool_bridge
from ...tools.pipeline import ToolPipeline, result_budget
from ...tools.registry import get_profile
from .config import CanTrustConfig

# 上游单次请求最多 100 条消息（2026-12-03 实测 400 "Too many messages"）。
# 长 agent 会话（几十轮工具调用）压平后仍会超限，必须在发上游前折叠。
MAX_UPSTREAM_MESSAGES = 100


class CanTrustError(Exception):
    def __init__(self, message: str, status_code: int = 502, kind: str = "upstream") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.kind = kind  # auth / rate_limit / content / upstream / internal


def _pipeline(payload: dict) -> ToolPipeline:
    """每个请求一份 pipeline：工具清单、tool_choice、历史都从 payload 来。"""
    return ToolPipeline(
        get_profile("cantrust"),
        tools=payload.get("tools") or [],
        tool_choice=payload.get("tool_choice"),
        messages=payload.get("messages") or [],
    )


def _text_of(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(
            (x.get("text") or "") for x in c
            if isinstance(x, dict) and x.get("type") == "text"
        )
    return ""


def _flatten_messages(messages: list, tools: list) -> list[dict]:
    """把 agent 消息压平成上游能接受的纯文本轮次（无空 content / 无 role=tool）。

    - assistant(空 content + tool_calls) → 文本化的工具调用行
    - role=tool → <tool_result> 块并入 user 轮
    - 其它保持原样（system/user/assistant 文本）

    ``tools`` 只为保持调用方签名一致，压平逻辑本身与工具清单无关。
    """
    id2name = tool_bridge.tool_name_by_id(messages)
    out: list[dict] = []
    pending_user: list[str] = []

    def flush_user():
        if pending_user:
            out.append({"role": "user", "content": "\n\n".join(pending_user)})
            pending_user.clear()

    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "system":
            flush_user()
            out.append({"role": "system", "content": _text_of(m)})
            continue
        if role == "tool":
            name = id2name.get(m.get("tool_call_id") or "", m.get("name") or "tool")
            content = _text_of(m) or "（工具执行完成，无输出）"
            pending_user.append(
                tool_bridge.render_tool_result(
                    name, content, budget=result_budget("cantrust")
                )
            )
            continue
        if role == "assistant":
            calls = m.get("tool_calls") or []
            text = _text_of(m)
            if calls:
                text = (text + "\n" if text else "") + tool_bridge.render_assistant_tool_calls(
                    calls, "", marker=get_profile("cantrust").marker
                )
            if text.strip():
                flush_user()
                out.append({"role": "assistant", "content": text})
            continue
        if role == "user":
            t = _text_of(m)
            if t.strip():
                pending_user.append(t)
            continue
    flush_user()

    # 上游不接受空 content：兜底清理
    clean = []
    for m in out:
        if not str(m.get("content") or "").strip():
            continue
        clean.append(m)
    if not clean or clean[-1].get("role") != "user":
        clean.append({"role": "user", "content": "Continue."})
    return clean


def _cap_messages(messages: list[dict], limit: int = MAX_UPSTREAM_MESSAGES) -> list[dict]:
    """把消息折叠到上游条数上限内：system 全留 + 首轮任务锚点 + 最近轮次。

    中间省略的旧轮次用一条合成 user 消息说明，避免模型以为对话从中间开始。
    """
    if len(messages) <= limit:
        return messages
    systems = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    if not rest:
        return systems[-limit:]
    # 预留 1 条给「省略说明」；首轮留 1 条作为任务锚点
    budget = max(1, limit - len(systems) - 1)
    head = rest[:1] if budget > 1 else []
    tail_n = max(0, budget - len(head))
    tail = rest[len(rest) - tail_n:] if tail_n else []
    omitted = len(rest) - len(head) - len(tail)
    if omitted <= 0:
        return systems + head + tail
    note = {
        "role": "user",
        "content": f"（较早的 {omitted} 条消息已省略，下面是最近的上下文）",
    }
    return systems + head + [note] + tail


def _usage(payload: dict, text: str) -> dict:
    # CanTrustAI 上游 usage 不可靠时用估算；仅在响应无 usage 时兜底
    pt = max(1, len(json.dumps(payload.get("messages") or [], ensure_ascii=False)) // 3)
    ct = max(1, len(text) // 3)
    return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}


class CanTrustClient:
    def __init__(self, config: CanTrustConfig, logger: Logger) -> None:
        self.config = config
        self.logger = logger
        self._stats = {
            "upstream_requests": 0,
            "rate_limit_hits": 0,
            "errors": 0,
        }

    def risk_stats(self) -> dict:
        """面板风险页展示用；无状态网关没有会话/缓存指标，只有请求计数。"""
        return {
            "sessions_created": 0,
            "sessions_deleted": 0,
            "cache_hit": 0,
            "cache_miss": 0,
            "cache_hit_rate": 0.0,
            "cache_size": 0,
            "active_sessions": 0,
            "upstream_requests": self._stats["upstream_requests"],
            "rate_limit_hits": self._stats["rate_limit_hits"],
            "daily_limit": int(getattr(self.config, "daily_request_limit", 0) or 0),
        }

    # ── HTTP ──
    def _post(self, body: dict, *, stream: bool = False, timeout: int | None = None):
        import urllib.request
        import urllib.error

        url = self.config.chat_url
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
        }
        req = urllib.request.Request(url, data=data, headers=headers)
        last_exc = None
        self._stats["upstream_requests"] += 1
        # 网络层偶发 SSL EOF / 连接重置：重试 2 次（HTTPError 立即分类处理）
        for attempt in range(3):
            try:
                return urllib.request.urlopen(req, timeout=timeout or self.config.request_timeout)
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "ignore")
                if e.code in (401, 403):
                    raise CanTrustError(f"CanTrustAI 鉴权失败: {raw[:200]}", e.code, "auth")
                if e.code == 429:
                    self._stats["rate_limit_hits"] += 1
                    raise CanTrustError(f"CanTrustAI 限流: {raw[:200]}", e.code, "rate_limit")
                if "content" in raw.lower() or "sensitive" in raw.lower():
                    raise CanTrustError(f"CanTrustAI 内容审核: {raw[:200]}", e.code, "content")
                raise CanTrustError(f"CanTrustAI HTTP {e.code}: {raw[:200]}", e.code)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.6 * (attempt + 1))
                    continue
        raise CanTrustError(f"CanTrustAI 请求失败: {last_exc}", 502)

    # ── 上游 payload ──
    def _upstream_payload(self, payload: dict, pipe: ToolPipeline, *,
                          force_tools: bool = False, extra_user: str = "",
                          stream: bool = False) -> dict:
        model = self.config.upstream_model(payload.get("model"))
        messages = _flatten_messages(payload.get("messages") or [], pipe.tools)
        if pipe.active:
            section = pipe.prepare().system_section
            if section:
                # 合并已有 system（追加，不覆盖）
                sys_msgs = [m for m in messages if m.get("role") == "system"]
                if sys_msgs:
                    sys_msgs[0]["content"] = sys_msgs[0]["content"] + "\n\n" + section
                else:
                    messages.insert(0, {"role": "system", "content": section})
        if force_tools and extra_user:
            messages.append({"role": "user", "content": extra_user})
        # 上游硬限制 100 条消息：nudge 追加后再折叠，确保最终不超限
        messages = _cap_messages(messages)
        body = {
            "model": model,
            "messages": messages,
            "max_tokens": int(payload.get("max_tokens") or 4096),
        }
        if stream:
            body["stream"] = True
        # 透传常见采样参数
        for k in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
            if k in payload:
                body[k] = payload[k]
        return body

    def _wants_nudge(self, payload: dict, pipe: ToolPipeline, calls: list) -> bool:
        """强制工具调用但没产出：按 profile 决定要不要追加严格指令重试。"""
        return (
            not calls
            and pipe.active
            and pipe.profile.nudge == "strict"
            and tool_bridge.is_forced_tool_choice(payload)
        )

    # ── 非流式 ──
    def chat_completion(self, payload: dict) -> dict:
        pipe = _pipeline(payload)
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        model = payload.get("model") or self.config.default_model

        def parse(resp):
            data = json.loads(resp.read().decode("utf-8", "ignore"))
            ch = (data.get("choices") or [{}])[0]
            msg = ch.get("message") or {}
            text = msg.get("content") or ""
            return text, pipe.finish(text)

        resp = self._post(self._upstream_payload(payload, pipe))
        text, fin = parse(resp)

        if self._wants_nudge(payload, pipe, fin.calls):
            nudge = tool_bridge.required_nudge(
                tag=None, marker=pipe.profile.marker, dsml=False
            )
            resp = self._post(
                self._upstream_payload(payload, pipe, force_tools=True, extra_user=nudge)
            )
            text, fin = parse(resp)
            if not fin.calls:
                raise CanTrustError(
                    "CanTrustAI 强制工具调用失败：模型未输出可解析的调用",
                    502, "upstream",
                )

        # 参数残缺自愈：模型漏必填项时带提示重试一次。残缺调用交给客户端执行
        # 必然失败，而补一句「你漏了什么」通常一次就能拿回完整调用。
        if fin.retry_hint and pipe.profile.nudge == "strict":
            retry = self._post(
                self._upstream_payload(
                    payload, pipe, force_tools=True, extra_user=fin.retry_hint
                )
            )
            text2, fin2 = parse(retry)
            if fin2.calls:
                text, fin = text2, fin2

        calls = fin.calls
        if calls:
            return {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": calls,
                    },
                    "finish_reason": "tool_calls",
                }],
                "usage": _usage(payload, text),
            }

        content = fin.content or "（无内容）"
        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }],
            "usage": _usage(payload, content),
        }

    # ── 流式 ──
    def stream_chat_completion(self, payload: dict):
        """yield `data: {...}\n\n` SSE 帧；工具标记扣住不外泄，收尾解析成 tool_calls。

        上游本身就是非流式语义（一次性给全文），这里不做逐字切片，只在收尾
        一次性下发——中间态扣留由工具层的解析/清洗负责。
        """
        pipe = _pipeline(payload)
        forced = pipe.active and tool_bridge.is_forced_tool_choice(payload) \
            and pipe.profile.nudge == "strict"
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        model = payload.get("model") or self.config.default_model

        def chunk(delta: dict, finish=None, usage=None) -> str:
            obj = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            if usage is not None:
                obj["usage"] = usage
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        yield chunk({"role": "assistant", "content": ""})

        def collect(body: dict) -> tuple[str, dict]:
            resp = self._post(body, stream=True)
            text = ""
            usage = {}
            for raw_line in resp:
                line = raw_line.decode("utf-8", "ignore") if isinstance(raw_line, bytes) else raw_line
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload_s = line[5:].strip()
                if payload_s == "[DONE]":
                    break
                try:
                    ev = json.loads(payload_s)
                except Exception:
                    continue
                ch = (ev.get("choices") or [{}])[0]
                delta = ch.get("delta") or {}
                text += delta.get("content") or ""
                if ev.get("usage"):
                    usage = ev["usage"]
            return text, usage

        text, usage = collect(self._upstream_payload(payload, pipe, stream=True))
        fin = pipe.finish(text)

        if not fin.calls and forced:
            nudge = tool_bridge.required_nudge(
                tag=None, marker=pipe.profile.marker, dsml=False
            )
            text, usage = collect(
                self._upstream_payload(payload, pipe, force_tools=True,
                                       extra_user=nudge, stream=True)
            )
            fin = pipe.finish(text)

        # 参数残缺自愈（与 chat_completion 同策略；上游非流式语义，
        # 此刻还没向客户端吐过正文，重试是安全的）
        if fin.retry_hint and pipe.profile.nudge == "strict":
            text2, usage2 = collect(
                self._upstream_payload(payload, pipe, force_tools=True,
                                       extra_user=fin.retry_hint, stream=True)
            )
            fin2 = pipe.finish(text2)
            if fin2.calls:
                text, fin, usage = text2, fin2, usage2

        calls = fin.calls
        if calls:
            for c in calls:
                yield chunk({
                    "tool_calls": [{
                        "index": 0,
                        "id": c["id"],
                        "type": "function",
                        "function": c["function"],
                    }]
                })
            yield chunk({}, finish="tool_calls", usage=usage or _usage(payload, text))
            return

        # 文本：剥掉标记后一次性下发（上游已是完整文本，逐字切分意义不大）
        out = fin.content or "（无内容）"
        yield chunk({"content": out})
        yield chunk({}, finish="stop", usage=usage or _usage(payload, out))
