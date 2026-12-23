"""通用 OpenAI 兼容站点客户端。

设计目标是「填地址 + Key 就能用」，所以策略是**原生优先、伪桥接兜底**：

1. 请求把 ``tools`` 原样带上（标准 API 站一般支持 function calling）；
2. 上游返回 ``tool_calls`` → 走工具层的 native 过滤（白名单 + 名字归一）；
3. 上游只回文本、但文本里有调用标记 → 用工具层解析（站点把工具清单当
   提示词吃掉了的情况）；
4. ``tool_choice=required`` 且两种都没拿到 → 注入一次工具清单重试（伪桥接）。

这样同一个适配器既能接原生支持工具的站，也能接只会聊天的站，不用用户选。

工具协议三态（``config.tool_proto``，面板可切）：
- ``auto``   上面的默认链路，行为不变；
- ``pseudo`` 强制伪桥接：``tools``/``tool_choice`` 绝不上游，每轮把工具协议
  注进 system、历史压平成纯文本轮次、回复文本解析出标准 tool_calls——
  接「有 Key 但 API 不支持工具调用」的站；
- ``native`` 与 auto 同链路（原生优先），语义上表示「只信上游原生调用」。
"""
from __future__ import annotations

import codecs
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


def _sse_payloads(response):
    """Only complete SSE events count, including multiline data and CRLF."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buffer = ""
    data: list[str] = []
    for raw in response:
        buffer += decoder.decode(raw) if isinstance(raw, bytes) else raw
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.removesuffix("\r")
            if not line:
                if data:
                    yield "\n".join(data)
                    data.clear()
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
    # An unterminated tail is not an SSE event or proof of completion.


def _close_response(response) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        close()


def _check_error(data: dict) -> None:
    error = data.get("error")
    if error:
        message = error.get("message") if isinstance(error, dict) else error
        raise OpenAICompatError(f"上游错误: {str(message or error)[:500]}")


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

    @property
    def _proto(self) -> str:
        """工具协议三态；config 缺字段/脏值一律回 auto（不能因配置打挂请求）。"""
        val = str(getattr(self.config, "tool_proto", "") or "auto").strip().lower()
        return val if val in ("auto", "pseudo", "native") else "auto"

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
        # 伪桥接：工具协议只活在提示词里，tools/tool_choice 绝不上游
        # （chat-only API 见到 tools 会 400 或静默忽略）
        skip = ("tools", "tool_choice") if self._proto == "pseudo" else ()
        for key in ("tools", "tool_choice", "temperature", "top_p",
                    "max_tokens", "presence_penalty", "frequency_penalty"):
            if key in skip:
                continue
            if key in payload and payload[key] is not None:
                body[key] = payload[key]
        if stream:
            body["stream"] = True
        return body

    def _pipeline(self, payload: dict) -> ToolPipeline:
        # 自定义 API 站默认 native（它自己会返回 tool_calls）；文本标记解析
        # 仍然保留为兜底——finish 在 native 为空时会走文本解析。
        # pseudo 时改道伪桥接链路：只做注入 + 文本解析，不认上游原生调用。
        profile = get_profile(self.provider)
        if self.provider not in BUILTIN_PROFILES:
            from dataclasses import replace

            if self._proto == "pseudo":
                profile = replace(profile, mode="pseudo")
            else:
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

        auto 模式的 forced 兜底仍在用（注入一次）；pseudo 全量桥接走下面的
        ``_shape_messages``（含历史压平）。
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

    # ── 伪桥接（pseudo 协议）的消息塑形 ─────────────────────
    @staticmethod
    def _assistant_calls_text(calls: list, profile) -> str:
        """assistant.tool_calls → 模型当初该输出的调用文本（按 profile.format）。

        历史压平时不能把调用丢掉：工具调用轮的 assistant.content 往往为空，
        只写正文模型就看不到「自己上一轮请求了什么」，后面的工具结果失去
        归属，实测会原地重发同一个调用（chatglm 压平的同款教训）。
        marker/dsml 有 tool_bridge 现成渲染器，tag/json 在此补齐。
        """
        fmt = profile.format if profile.format in ("dsml", "tag", "marker", "json") else "marker"
        if fmt == "dsml":
            return tool_bridge.render_dsml_assistant_tool_calls(calls)
        lines: list[str] = []
        for c in calls or []:
            if not isinstance(c, dict):
                continue
            fn = c.get("function") or {}
            name = fn.get("name") or ""
            if not name:
                continue
            args = tool_bridge.normalize_arguments(fn.get("arguments"))
            blob = json.dumps({"name": name, "arguments": args}, ensure_ascii=False)
            if fmt == "tag":
                lines.append(f"<{profile.tag}>{blob}</{profile.tag}>")
            elif fmt == "marker":
                lines.append(f"{profile.marker}{blob}")
            else:  # json
                lines.append(blob)
        return "\n".join(lines)

    def _shape_messages(self, payload: dict, pipe: ToolPipeline, hint: str = "") -> list:
        """pseudo 协议的整轮塑形：上游只能看到 system/user/assistant 纯文本。

        - 每轮把工具清单注进首条 system（无则插入）——上游无状态，
          不能依赖 profile 的注入范围；
        - ``assistant.tool_calls`` → 按格式序列化进正文（见 _assistant_calls_text）；
        - ``role:"tool"`` → 合并进一条 user 文本（「工具 X 的结果：…」），
          结果按 profile.result_budget 截断（0=不截断）；连续多条结果合并在
          同一条 user 里，避免上游见到碎片轮次；
        - hint（重试提示/加强指令）追加为末尾 user。
        """
        msgs = [dict(m) for m in (payload.get("messages") or []) if isinstance(m, dict)]
        id2name = tool_bridge.tool_name_by_id(msgs)
        budget = int(pipe.profile.result_budget or 0)
        out: list = []
        pending: list[str] = []

        def flush_user() -> None:
            if pending:
                out.append({"role": "user", "content": "\n\n".join(pending)})
                pending.clear()

        for m in msgs:
            role = m.get("role")
            if role == "system":
                flush_user()
                out.append({"role": "system", "content": tool_bridge.text_of(m)})
                continue
            if role == "tool":
                name = id2name.get(m.get("tool_call_id") or "", m.get("name") or "tool")
                content = tool_bridge.text_of(m) or "（工具执行完成，无输出）"
                pending.append(
                    f"工具 {name} 的结果：\n{tool_bridge.budget_text(content, budget)}"
                )
                continue
            if role == "assistant":
                calls = m.get("tool_calls") or []
                text = tool_bridge.text_of(m)
                if calls and pipe.active:
                    rendered = self._assistant_calls_text(calls, pipe.profile)
                    text = (text + "\n" if text else "") + rendered
                if text.strip():
                    flush_user()
                    out.append({"role": "assistant", "content": text})
                continue
            # user 与其它角色（developer 等）：都并入 user 文本轮
            t = tool_bridge.text_of(m)
            if t.strip():
                pending.append(t)
        flush_user()

        if pipe.active:
            section = render_tools_prompt(pipe.tools, pipe.profile)
            if section:
                for m in out:
                    if m.get("role") == "system":
                        m["content"] = (m.get("content") or "") + "\n\n" + section
                        break
                else:
                    out.insert(0, {"role": "system", "content": section})
        if hint:
            out.append({"role": "user", "content": hint})
        elif out and out[-1].get("role") != "user":
            # 严格的上游一般要求末轮是 user；历史以 assistant 收尾时兜底
            out.append({"role": "user", "content": "Continue."})
        return out

    @staticmethod
    def _usage(data: dict, payload: dict, text: str) -> dict:
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict) and usage.get("total_tokens"):
            return usage
        pt = max(1, len(json.dumps(payload.get("messages") or [], ensure_ascii=False)) // 3)
        ct = max(1, len(text or "") // 3)
        return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}

    def _completion(self, model, chat_id, created, payload, content, calls, data):
        choice = (data.get("choices") or [{}])[0]
        upstream = choice.get("message") or {}
        message = {"role": "assistant", "content": None if calls else (content or "（无内容）")}
        if calls:
            message["tool_calls"] = calls
        if "reasoning_content" in upstream:
            message["reasoning_content"] = upstream["reasoning_content"]
            if not calls and not content:
                message["content"] = upstream.get("content")
        reason = choice.get("finish_reason") or "stop"
        if reason in ("stop", "tool_calls"):
            reason = "tool_calls" if calls else "stop"
        return {
            "id": chat_id, "object": "chat.completion", "created": created,
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": reason}],
            "usage": self._usage(data, payload, (content or "") + str(upstream.get("reasoning_content") or "")),
        }

    # ── 非流式 ──
    def chat_completion(self, payload: dict) -> dict:
        model = payload.get("model") or self.config.default_model
        chat_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        pipe = self._pipeline(payload)
        messages = payload.get("messages") or []

        def one(msgs: list) -> tuple[str, list, dict]:
            resp = self._open(self.config.chat_url, self._body(payload, msgs, stream=False))
            try:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            finally:
                _close_response(resp)
            _check_error(data)
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            return str(msg.get("content") or ""), list(msg.get("tool_calls") or []), data

        if self._proto == "pseudo":
            return self._chat_pseudo(payload, pipe, one, model, chat_id, created)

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
        return self._completion(model, chat_id, created, payload, content, calls, data)

    def _chat_pseudo(self, payload: dict, pipe: ToolPipeline, one, model, chat_id, created) -> dict:
        """pseudo 协议的非流式：塑形 → 纯文本问一轮 → 解析标准 tool_calls。

        与 auto 的差异：tools/tool_choice 绝不上游（_body 已剥）；历史压平
        （_shape_messages，含每轮注入）；finish 只认文本解析（不传原生调用）；
        forced tool_choice 不再「注入一次」——清单每轮都在，缺调用时只补一次
        加强指令。
        """
        shaped = self._shape_messages(payload, pipe)
        text, _native, data = one(shaped)
        res = pipe.finish(text) if pipe.active else None
        calls = res.calls if res else []

        # 参数残缺自愈（与 auto 同款）：塑形后追加重试提示再问一轮
        if res is not None and res.retry_hint and pipe.profile.nudge == "strict":
            t2, _n2, d2 = one(self._shape_messages(payload, pipe, hint=res.retry_hint))
            r2 = pipe.finish(t2)
            if r2.calls:
                text, res, data, calls = t2, r2, d2, r2.calls

        if not calls and pipe.active and tool_bridge.is_forced_tool_choice(payload):
            fmt = pipe.profile.format
            if fmt == "json":
                nudge = tool_bridge.REQUIRED_NUDGE.format(
                    example='{"name":"工具名","arguments":{"参数名":值}}'
                )
            else:
                nudge = tool_bridge.required_nudge(
                    dsml=(fmt == "dsml"),
                    tag=pipe.profile.tag if fmt == "tag" else None,
                    marker=pipe.profile.marker if fmt == "marker" else None,
                )
            t3, _n3, d3 = one(self._shape_messages(payload, pipe, hint=nudge))
            r3 = pipe.finish(t3)
            if r3.calls:
                text, res, data, calls = t3, r3, d3, r3.calls

        content = res.content if res else text
        return self._completion(model, chat_id, created, payload, content, calls, data)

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

        # pseudo 协议：请求前压平历史 + 每轮注入工具协议；流式读取与扣留
        # 逻辑与 auto 共用（chat-only 上游不会回原生 tool_calls，
        # native_streamed 天然为 False，轮末走文本解析分支）。
        req_msgs = (
            self._shape_messages(payload, pipe)
            if self._proto == "pseudo"
            else (payload.get("messages") or [])
        )
        resp = self._open(
            self.config.chat_url,
            self._body(payload, req_msgs, stream=True),
            stream=True,
        )
        text = ""
        emitted = ""
        native_streamed = False
        usage = None
        finish_reason = None
        done_seen = False
        try:
            for s in _sse_payloads(resp):
                if s.strip() == "[DONE]":
                    done_seen = True
                    break
                try:
                    ev = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                _check_error(ev)
                if ev.get("usage") is not None:
                    usage = ev["usage"]
                ch = (ev.get("choices") or [{}])[0]
                delta = ch.get("delta") or {}
                if delta.get("tool_calls"):
                    native_streamed = True
                    for tc in delta["tool_calls"]:
                        yield chunk({"tool_calls": [tc]})
                if "reasoning_content" in delta:
                    yield chunk({"reasoning_content": delta["reasoning_content"]})
                piece = delta.get("content") or ""
                if piece:
                    text += piece
                    safe = pipe.feed(piece) if pipe.active else piece
                    if safe:
                        emitted += safe
                        yield chunk({"content": safe})
                if ch.get("finish_reason"):
                    finish_reason = ch["finish_reason"]
        finally:
            _close_response(resp)
        if not done_seen and finish_reason is None:
            raise OpenAICompatError(
                "上游流在完成事件前结束", 502, "upstream_incomplete"
            )

        res = pipe.finish(text) if pipe.active else None
        if native_streamed:
            # 上游已按 OpenAI 形状流式下发，原生优先
            yield chunk({}, finish=(finish_reason if finish_reason not in (None, "stop") else "tool_calls"), usage=usage)
            yield "data: [DONE]\n\n"
            return
        if res and res.calls:
            for i, c in enumerate(res.calls):
                yield chunk({"tool_calls": [{"index": i, "id": c["id"],
                                             "type": "function",
                                             "function": c["function"]}]})
            yield chunk({}, finish=(finish_reason if finish_reason not in (None, "stop") else "tool_calls"), usage=usage)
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
        yield chunk({}, finish=finish_reason or "stop", usage=usage)
        yield "data: [DONE]\n\n"
