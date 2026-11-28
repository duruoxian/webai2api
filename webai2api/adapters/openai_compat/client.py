"""通用 OpenAI 兼容站点客户端。

设计目标是「填地址 + Key 就能用」，所以策略是**原生优先、伪桥接兜底**：

1. 请求把 ``tools`` 原样带上（标准 API 站一般支持 function calling）；
2. 上游返回 ``tool_calls`` → 走工具层的 native 过滤（白名单 + 名字归一）；
3. 上游只回文本、但文本里有调用标记 → 用工具层解析（站点把工具清单当
   提示词吃掉了的情况）；
4. ``tool_choice=required`` 且两种都没拿到 → 注入一次工具清单重试（伪桥接）。

这样同一个适配器既能接原生支持工具的站，也能接只会聊天的站，不用用户选。
"""
from __future__ import annotations

import json
import time
import uuid
from logging import Logger

from ...adapters import tool_bridge
from ...tools.pipeline import ToolPipeline
from ...tools.profile import BUILTIN_PROFILES
from ...tools.prompts import render_tools_prompt
from ...tools.registry import get_profile
from .config import OpenAICompatConfig


class OpenAICompatError(Exception):
    def __init__(self, message: str, status_code: int = 502, kind: str = "upstream") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.kind = kind


class OpenAICompatClient:
    def __init__(self, config: OpenAICompatConfig, logger: Logger) -> None:
        self.config = config
        self.logger = logger
        self.provider = config.provider
        self._stats = {"upstream_requests": 0, "rate_limit_hits": 0, "errors": 0}

    # ── 状态汇报（面板风险页）──
    def risk_stats(self) -> dict:
        return {
            "sessions_created": 0, "sessions_deleted": 0,
            "cache_hit": 0, "cache_miss": 0, "cache_hit_rate": 0.0,
            "cache_size": 0, "active_sessions": 0,
            "upstream_requests": self._stats["upstream_requests"],
            "rate_limit_hits": self._stats["rate_limit_hits"],
            "daily_limit": int(self.config.daily_request_limit or 0),
        }

    # ── HTTP ──
    def _open(self, url: str, body: dict | None = None, *, stream: bool = False):
        import urllib.error
        import urllib.request

        data = None
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Accept"] = "text/event-stream" if stream else "application/json"
        req = urllib.request.Request(url, data=data, headers=headers)
        self._stats["upstream_requests"] += 1
        last: Exception | None = None
        for attempt in range(3):
            try:
                return urllib.request.urlopen(req, timeout=self.config.timeout)
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "ignore")
                if e.code in (401, 403):
                    raise OpenAICompatError(f"鉴权失败: {raw[:200]}", e.code, "auth")
                if e.code == 429:
                    self._stats["rate_limit_hits"] += 1
                    raise OpenAICompatError(f"限流: {raw[:200]}", e.code, "rate_limit")
                if e.code == 404:
                    raise OpenAICompatError(
                        f"接口不存在（检查地址是否以 /v1 结尾）: {url}", 404, "config"
                    )
                raise OpenAICompatError(f"HTTP {e.code}: {raw[:200]}", e.code)
            except Exception as exc:  # noqa: BLE001
                last = exc
                if attempt < 2:
                    time.sleep(0.6 * (attempt + 1))
        raise OpenAICompatError(f"请求失败: {last}", 502)

    # ── 模型发现（面板新建站点时自动调用）──
    def list_models(self) -> list[str]:
        """GET {base}/models；失败返回空（发现层还有本机数据兜底）。"""
        try:
            resp = self._open(self.config.models_url)
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("%s 模型清单拉取失败: %s", self.provider, exc)
            return []
        rows = data.get("data") if isinstance(data, dict) else data
        out: list[str] = []
        for item in rows or []:
            mid = item.get("id") if isinstance(item, dict) else item
            mid = str(mid or "").strip()
            if mid and mid not in out:
                out.append(mid)
        return out

    # ── 请求体 ──
    def _body(self, payload: dict, messages: list, *, stream: bool) -> dict:
        body: dict = {
            "model": self.config.upstream_model(payload.get("model")),
            "messages": messages,
        }
        for key in ("tools", "tool_choice", "temperature", "top_p",
                    "max_tokens", "presence_penalty", "frequency_penalty"):
            if key in payload and payload[key] is not None:
                body[key] = payload[key]
        if stream:
            body["stream"] = True
        return body

    def _pipeline(self, payload: dict) -> ToolPipeline:
        # 自定义 API 站默认 native（它自己会返回 tool_calls）；文本标记解析
        # 仍然保留为兜底——finish 在 native 为空时会走文本解析。
        profile = get_profile(self.provider)
        if self.provider not in BUILTIN_PROFILES:
            from dataclasses import replace

            profile = replace(profile, mode="native")
        return ToolPipeline(
            profile,
            tools=payload.get("tools") or [],
            tool_choice=payload.get("tool_choice"),
            messages=payload.get("messages") or [],
        )

    def _pseudo_messages(self, payload: dict, pipe: ToolPipeline, hint: str = "") -> list:
        """伪桥接一轮：把工具清单（和可选重试提示）并进 system。

        这里直接渲染清单而不是走 ``prepare()``：自定义站点是无状态的，
        每轮都得带清单（不能依赖 profile 的注入范围）。
        """
        msgs = [dict(m) for m in (payload.get("messages") or []) if isinstance(m, dict)]
        section = render_tools_prompt(pipe.tools, pipe.profile)
        if section:
            for m in msgs:
                if m.get("role") == "system":
                    m["content"] = (m.get("content") or "") + "\n\n" + section
                    break
            else:
                msgs.insert(0, {"role": "system", "content": section})
        if hint:
            msgs.append({"role": "user", "content": hint})
        return msgs

    @staticmethod
    def _usage(data: dict, payload: dict, text: str) -> dict:
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict) and usage.get("total_tokens"):
            return usage
        pt = max(1, len(json.dumps(payload.get("messages") or [], ensure_ascii=False)) // 3)
        ct = max(1, len(text or "") // 3)
        return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}

    # ── 非流式 ──
    def chat_completion(self, payload: dict) -> dict:
        model = payload.get("model") or self.config.default_model
        chat_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        pipe = self._pipeline(payload)
        messages = payload.get("messages") or []

        def one(msgs: list) -> tuple[str, list, dict]:
            resp = self._open(self.config.chat_url, self._body(payload, msgs, stream=False))
            data = json.loads(resp.read().decode("utf-8", "ignore"))
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            return str(msg.get("content") or ""), list(msg.get("tool_calls") or []), data

        text, native, data = one(messages)
        res = pipe.finish(text, native_calls=native) if pipe.active else None
        calls = res.calls if res else native

        # 参数残缺自愈：native 站与文本兜底都可能只给半套参数
        if res is not None and res.retry_hint and pipe.profile.nudge == "strict":
            t2, n2, d2 = one(
                list(messages) + [{"role": "user", "content": res.retry_hint}]
            )
            r2 = pipe.finish(t2, native_calls=n2)
            if r2.calls:
                text, res, data, calls = t2, r2, d2, r2.calls

        if not calls and pipe.active and tool_bridge.is_forced_tool_choice(payload):
            # 原生没给、文本也没解析出：按伪桥接注入一次再问
            text, native, data = one(self._pseudo_messages(payload, pipe))
            res = pipe.finish(text, native_calls=native)
            calls = res.calls
        content = res.content if res else text
        usage = self._usage(data, payload, content)

        if calls:
            return {
                "id": chat_id, "object": "chat.completion", "created": created,
                "model": model,
                "choices": [{"index": 0,
                             "message": {"role": "assistant", "content": None,
                                         "tool_calls": calls},
                             "finish_reason": "tool_calls"}],
                "usage": usage,
            }
        return {
            "id": chat_id, "object": "chat.completion", "created": created,
            "model": model,
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": content or "（无内容）"},
                         "finish_reason": "stop"}],
            "usage": usage,
        }

    # ── 流式 ──
    def stream_chat_completion(self, payload: dict):
        model = payload.get("model") or self.config.default_model
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        pipe = self._pipeline(payload)

        def chunk(delta: dict, finish=None, usage=None) -> str:
            obj = {"id": cid, "object": "chat.completion.chunk", "created": created,
                   "model": model,
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if usage is not None:
                obj["usage"] = usage
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        yield chunk({"role": "assistant", "content": ""})

        resp = self._open(
            self.config.chat_url,
            self._body(payload, payload.get("messages") or [], stream=True),
            stream=True,
        )
        text = ""
        emitted = ""
        native_streamed = False
        usage = None
        for raw_line in resp:
            line = raw_line.decode("utf-8", "ignore") if isinstance(raw_line, bytes) else raw_line
            line = line.strip()
            if not line.startswith("data:"):
                continue
            s = line[5:].strip()
            if s == "[DONE]":
                break
            try:
                ev = json.loads(s)
            except Exception:
                continue
            if ev.get("usage"):
                usage = ev["usage"]
            ch = (ev.get("choices") or [{}])[0]
            delta = ch.get("delta") or {}
            if delta.get("tool_calls"):
                native_streamed = True
                for tc in delta["tool_calls"]:
                    yield chunk({"tool_calls": [tc]})
            piece = delta.get("content") or ""
            if piece:
                text += piece
                safe = pipe.feed(piece) if pipe.active else piece
                if safe:
                    emitted += safe
                    yield chunk({"content": safe})
            if ch.get("finish_reason") == "tool_calls":
                native_streamed = True

        res = pipe.finish(text) if pipe.active else None
        if native_streamed:
            # 上游已按 OpenAI 形状流式下发，原生优先
            yield chunk({}, finish="tool_calls", usage=usage)
            yield "data: [DONE]\n\n"
            return
        if res and res.calls:
            for i, c in enumerate(res.calls):
                yield chunk({"tool_calls": [{"index": i, "id": c["id"],
                                             "type": "function",
                                             "function": c["function"]}]})
            yield chunk({}, finish="tool_calls", usage=usage)
            yield "data: [DONE]\n\n"
            return

        full = res.content if res else text
        # 扣留器可能还攥着尾巴（不足一个 opener 长度），收尾时补发差额。
        # 只有「已发内容是全文前缀」时才能算差，否则宁可少发也不重复。
        if full.startswith(emitted):
            rest = full[len(emitted):]
        elif not emitted:
            rest = full
        else:
            rest = ""
        if rest:
            yield chunk({"content": rest})
        yield chunk({}, finish="stop", usage=usage)
        yield "data: [DONE]\n\n"
