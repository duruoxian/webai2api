"""腾讯元宝网页版客户端（P5）：通过每账号隐藏 WebView2 中继会话发请求。

入口仍是 OpenAI 兼容的 `chat_completion` / `stream_chat_completion`；
中继进程（`webai2api.relay_host --kind yuanbao`）由 `BrowserSessionHost`
按需拉起，页面里的签名/请求由 `yuanbao_browser` 的注入 JS 调用元宝页面
自身模块完成。本模块只做协议适配、工具桥接、usage 估算和错误归一。
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from logging import Logger

from .. import reasoning_bridge, tool_bridge
from ... import models_config
from ...errors import single_send_failure
from ...tools.pipeline import ToolPipeline, result_budget
from ...tools.profile import default_profile
from ...tools.prompts import render_tools_prompt
from .config import ModeSelectionError, YuanbaoWebConfig, select_model_mode

PROVIDER = "yuanbao"


class YuanbaoWebError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502,
                 code: str = "yuanbao_web_error") -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code or "yuanbao_web_error")


def _content_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in (None, "text", "input_text"):
                    txt = item.get("text")
                    if txt is None:
                        txt = item.get("content")
                    if isinstance(txt, str):
                        parts.append(txt)
        return "".join(parts)
    return str(content)


def _text_of(msg: dict) -> str:
    if not isinstance(msg, dict):
        return ""
    return tool_bridge.text_of(msg) or _content_text(msg.get("content"))


def _active_tools(payload: dict) -> list:
    tools = payload.get("tools") or []
    if not isinstance(tools, list) or not tools:
        return []
    tc = payload.get("tool_choice")
    if tc == "none" or (isinstance(tc, dict) and tc.get("type") == "none"):
        return []
    return [t for t in tools if isinstance(t, dict)]


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk / 1.5 + other / 4))


def _usage(payload: dict, text: str, reasoning: str = "") -> dict:
    prompt = "\n".join(
        _text_of(m) for m in (payload.get("messages") or []) if isinstance(m, dict)
    )
    p = max(1, _estimate_tokens(prompt))
    c = max(1, _estimate_tokens(text or "") + _estimate_tokens(reasoning or ""))
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def _flatten_prompt(messages: list, tools: list, profile) -> tuple[str, bool]:
    """把 OpenAI messages 压平成元宝网页的单条 prompt（无状态：每次新会话）。"""
    system_parts: list[str] = []
    parts: list[str] = []
    id_to_name: dict[str, str] = {}
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role == "system":
            txt = _text_of(m).strip()
            if txt:
                system_parts.append(txt)
        elif role == "assistant":
            txt = _text_of(m).strip()
            calls = m.get("tool_calls") if isinstance(m.get("tool_calls"), list) else []
            if calls:
                rendered: list[str] = []
                for c in calls:
                    if not isinstance(c, dict):
                        continue
                    fn = c.get("function") if isinstance(c.get("function"), dict) else {}
                    name = str(fn.get("name") or "").strip()
                    raw_args = fn.get("arguments")
                    args = raw_args
                    if isinstance(raw_args, str):
                        try:
                            args = json.loads(raw_args)
                        except Exception:  # noqa: BLE001
                            args = raw_args
                    if call_id := str(c.get("id") or ""):
                        if name:
                            id_to_name[call_id] = name
                    if name:
                        rendered.append(
                            "<tool_call>"
                            + json.dumps({"name": name, "arguments": args}, ensure_ascii=False)
                            + "</tool_call>"
                        )
                body = (txt + "\n" if txt else "") + "\n".join(rendered)
                if body.strip():
                    parts.append("[assistant]\n" + body)
            elif txt:
                parts.append("[assistant]\n" + txt)
        elif role == "tool":
            txt = _text_of(m).strip() or "（工具执行完成，无输出）"
            name = str(m.get("name") or "").strip()
            if not name:
                name = id_to_name.get(str(m.get("tool_call_id") or ""), "tool")
            block = tool_bridge.render_tool_result(
                name, txt, tag="tool_result", budget=result_budget(PROVIDER)
            )
            parts.append("[tool]\n" + block)
        else:
            txt = _text_of(m).strip()
            if txt:
                parts.append("[user]\n" + txt)
    tools_active = bool(tools)
    if tools_active:
        instr = render_tools_prompt(tools, profile)
        if instr.strip():
            system_parts.append(instr)
    if len(parts) == 1 and parts[0].startswith("[user]\n"):
        body_text = parts[0][len("[user]\n"):]
    else:
        body_text = "\n\n".join(parts)
    prompt = "\n\n".join([p for p in system_parts if p.strip()] + ([body_text] if body_text.strip() else []))
    return prompt.strip(), tools_active


class YuanbaoWebClient:
    provider = provider_id = PROVIDER
    native_tools = False
    supports_image = False

    def __init__(self, config: YuanbaoWebConfig, logger: Logger | None = None) -> None:
        self.config = config
        self.logger = logger
        self._relay_lock = threading.Lock()
        self._relay_port = 0
        self._closed = False
        self._request_lock = threading.Lock()
        # Gateway request IDs stay stable while a bounded tool repair gets its
        # own wire ID (otherwise the relay would replay the first attempt).
        self._active_requests: dict[str, tuple[str, int]] = {}
        self._abort_requested: set[str] = set()
        self._abort_results: dict[str, dict] = {}

    # ── 中继生命周期 ─────────────────────────────────────
    def _relay_token(self) -> str:
        try:
            from ...browser_session import state as relay_state

            return relay_state.relay_token(self.config.account_id)
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _health_detail(port: int, token: str) -> dict:
        if not port or not token:
            return {}
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(port)}/health?detail=1",
            headers={"X-Relay-Token": token},
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _ensure_relay(self) -> int:
        with self._relay_lock:
            if self._relay_port:
                return self._relay_port
            from ...browser_session import BrowserSessionHost

            host = BrowserSessionHost(
                kind="yuanbao", logger=self.logger,
                account={"id": self.config.account_id, "provider": PROVIDER},
            )
            try:
                port = int(host.ensure(
                    self.config.account_id,
                    timeout=float(self.config.relay_start_timeout),
                ))
            except Exception as exc:  # noqa: BLE001
                raise YuanbaoWebError(
                    f"元宝中继启动失败，请稍后重试（{str(exc)[:160]}）",
                    status_code=503, code="relay_unavailable",
                ) from None
            # 等页面真正加载完成（page_build 由页面 worker 写入）；未登录时
            # 立刻报需重新登录，不空等完整超时。
            token = self._relay_token()
            detail: dict = {}
            deadline = time.time() + min(30.0, max(8.0, float(self.config.relay_start_timeout)))
            while time.time() < deadline:
                detail = self._health_detail(port, token)
                if detail and str(detail.get("page_build") or "").strip():
                    break
                if detail and detail.get("login_ok") is False and detail.get("page_ready") is False:
                    # 页面尚未就绪：先继续等（profile 可能刚生成）
                    pass
                time.sleep(0.4)
            if detail and str(detail.get("page_build") or "").strip():
                if not detail.get("logged_in", True):
                    raise YuanbaoWebError(
                        "元宝登录已失效，请在 Magpie 里重新登录该账号",
                        status_code=401, code="login_required",
                    )
            else:
                # 页面可能加载很慢（首次冷启动）或驱动还没跑起来：不缓存端口。
                raise YuanbaoWebError(
                    "元宝页面尚未就绪，请稍后重试",
                    status_code=503, code="page_not_ready",
                )
            self._relay_port = port
            return port

    def _drop_relay_port(self) -> None:
        with self._relay_lock:
            self._relay_port = 0

    def fetch_model_catalog(
        self, *, start_relay: bool = False, timeout_s: float = 15.0
    ) -> dict:
        """Read the sanitized model catalog from the Yuanbao browser relay."""
        port = 0
        with self._relay_lock:
            port = int(self._relay_port or 0)
        if not port and start_relay:
            port = self._ensure_relay()
        elif not port:
            try:
                from ...browser_session import state as relay_state

                st = relay_state.read_state(self.config.account_id)
                port = int(st.get("port") or 0)
            except Exception:  # noqa: BLE001
                port = 0
        if not port:
            raise YuanbaoWebError(
                "元宝中继未运行，无法读取模型目录",
                status_code=503,
                code="relay_unavailable",
            )
        token = self._relay_token()
        if not token:
            raise YuanbaoWebError(
                "元宝中继鉴权令牌缺失，请重试",
                status_code=503,
                code="relay_token_missing",
            )
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/models",
            headers={"Accept": "application/json", "X-Relay-Token": token},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
                data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            raise YuanbaoWebError(
                f"元宝模型目录读取失败 (HTTP {exc.code})",
                status_code=exc.code,
                code="model_catalog_unavailable",
            ) from None
        except Exception as exc:  # noqa: BLE001
            raise YuanbaoWebError(
                f"元宝模型目录读取失败: {type(exc).__name__}",
                status_code=503,
                code="model_catalog_unavailable",
            ) from None
        if not isinstance(data, dict):
            raise YuanbaoWebError(
                "元宝模型目录结构不可用",
                status_code=502,
                code="model_catalog_unavailable",
            )
        return data

    # ── 请求体 ───────────────────────────────────────────
    def _relay_body(self, payload: dict) -> dict:
        if self._closed:
            raise YuanbaoWebError("元宝客户端已关闭", status_code=503, code="client_closed")
        model = str(payload.get("model") or self.config.default_model or "").strip()
        try:
            spec = models_config.internal_spec(model)
        except Exception:  # noqa: BLE001
            spec = None
        try:
            chat_model_id, functions = select_model_mode(spec, payload.get("reasoning_effort"))
        except ModeSelectionError as exc:
            raise YuanbaoWebError(str(exc), status_code=400, code=exc.code) from None
        model_literal = str(getattr(spec, "model_literal", "") or "").strip()
        if not chat_model_id or not model_literal:
            raise YuanbaoWebError(
                "元宝模型映射缺失，请检查模型目录中的内部字段（chat_model_id/model_literal）",
                status_code=400, code="model_unmapped",
            )
        messages = [m for m in (payload.get("messages") or []) if isinstance(m, dict)]
        tools = _active_tools(payload)
        profile = default_profile(PROVIDER)
        prompt, tools_active = _flatten_prompt(messages, tools, profile)
        if not prompt.strip():
            raise YuanbaoWebError("请求提示词为空", status_code=400, code="empty_prompt")
        request_id = str(payload.get("_wapi_request_id") or "").strip() or uuid.uuid4().hex
        conv_key = str(payload.get("_wapi_conv_key") or "").strip() or uuid.uuid4().hex
        return {
            "req_id": request_id,
            "conv_key": conv_key,
            "prompt": prompt,
            "model": {
                "chat_model_id": chat_model_id,
                "parent_model_id": str(getattr(spec, "parent_model_id", "") or "").strip(),
                "model_literal": model_literal,
                "support_functions": [str(x) for x in functions if str(x).strip()],
            },
            "search": bool(self.config.search_enabled),
            "_tools": tools if tools_active else [],
        }

    # ── 中继流式事件 ─────────────────────────────────────
    def _relay_events(self, payload: dict):
        from ..base import SessionBusyError

        body = self._relay_body(payload)
        tools = body.pop("_tools", [])
        port = self._ensure_relay()
        token = self._relay_token()
        if not token:
            self._drop_relay_port()
            raise YuanbaoWebError(
                "元宝中继鉴权令牌缺失，请重试", status_code=503, code="relay_token_missing"
            )
        request_id = body["req_id"]
        parent_id = str(payload.get("_wapi_parent_request_id") or request_id)

        def release_request():
            with self._request_lock:
                if self._active_requests.get(parent_id) == (request_id, port):
                    self._active_requests.pop(parent_id, None)
                self._abort_requested.discard(request_id)
                self._abort_results.pop(request_id, None)

        with self._request_lock:
            self._active_requests[parent_id] = (request_id, port)
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/chat",
            data=raw, method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "X-Relay-Token": token,
            },
        )
        try:
            resp = urllib.request.urlopen(req, timeout=float(self.config.request_timeout))
        except urllib.error.HTTPError as exc:
            release_request()
            # 中继有响应（409/4xx/5xx），端口仍可用；不要清掉，否则下一次
            # 请求会误触发重新拉起中继（session_busy 不该重启宿主）。
            text = ""
            try:
                text = exc.read().decode("utf-8", "replace")[:1000]
            except Exception:  # noqa: BLE001
                pass
            finally:
                try:
                    exc.close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                data = json.loads(text)
            except Exception:  # noqa: BLE001
                data = {}
            if exc.code == 409 or data.get("error") == "session_busy":
                delay = data.get("retry_after_ms")
                if not isinstance(delay, int) or isinstance(delay, bool):
                    delay = 1000
                raise SessionBusyError(
                    reason=str(data.get("reason") or "busy"),
                    same_conv=data.get("same_conv") is True,
                    retry_after_ms=delay,
                ) from None
            msg = str(data.get("error") or data.get("message") or f"元宝中继 HTTP {exc.code}")
            if exc.code in (401, 403) and "登录" not in msg:
                msg = "元宝登录已失效，请在 Magpie 里重新登录该账号"
            elif exc.code == 429 and "频繁" not in msg:
                msg = "元宝请求过于频繁，请稍后重试"
            raise YuanbaoWebError(msg[:500], status_code=exc.code, code=str(data.get("code") or "relay_error")) from None
        except (TimeoutError, socket.timeout):
            self.abort(request_id)
            release_request()
            self._drop_relay_port()
            raise YuanbaoWebError("元宝响应超时，请重试或换用其他模型", status_code=504, code="upstream_timeout") from None
        except Exception as exc:  # noqa: BLE001
            self.abort(request_id)
            release_request()
            self._drop_relay_port()
            raise YuanbaoWebError(
                f"元宝中继连接失败，请稍后重试（{str(exc)[:160]}）",
                status_code=503, code="relay_unavailable",
            ) from None
        done_seen = False
        terminal_seen = False
        data_lines: list[str] = []

        def raise_if_cancelled():
            with self._request_lock:
                cancelled = request_id in self._abort_requested or request_id in self._abort_results
            if cancelled:
                raise YuanbaoWebError(
                    "元宝请求已取消", status_code=499, code="request_cancelled"
                )

        try:
            if self._closed:
                raise YuanbaoWebError("元宝客户端已关闭", status_code=503, code="client_closed")
            while True:
                raise_if_cancelled()
                try:
                    raw_line = resp.readline()
                except (TimeoutError, socket.timeout):
                    raise YuanbaoWebError(
                        "元宝响应超时，请重试或换用其他模型",
                        status_code=504, code="upstream_timeout",
                    ) from None
                # A stop may complete while readline blocks, including exactly
                # as the upstream done delimiter arrives. It is not a success.
                raise_if_cancelled()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", "replace") if isinstance(raw_line, bytes) else str(raw_line)
                line = line.rstrip("\r\n")
                if line == "":
                    if not data_lines:
                        continue
                    payload_txt = "\n".join(data_lines)
                    data_lines.clear()
                elif line.startswith("data:"):
                    payload_txt = line[5:]
                    if payload_txt.startswith(" "):
                        payload_txt = payload_txt[1:]
                    data_lines.append(payload_txt)
                    continue
                else:
                    continue
                if not payload_txt:
                    continue
                try:
                    event = json.loads(payload_txt)
                except Exception:  # noqa: BLE001
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("req_id") not in (None, "", request_id):
                    raise YuanbaoWebError(
                        "元宝中继请求标识不匹配", status_code=502, code="request_id_mismatch"
                    )
                typ = str(event.get("type") or "")
                if typ == "error":
                    terminal_seen = True
                    msg = str(event.get("message") or "元宝上游错误")[:500]
                    code = str(event.get("code") or "upstream_error")
                    status = event.get("status")
                    if not isinstance(status, int) or isinstance(status, bool) or not 400 <= status <= 599:
                        status = 502
                    if code == "session_busy" or status == 409:
                        raise SessionBusyError(reason=str(event.get("reason") or "busy"))
                    if payload.get("_wapi_single_send"):
                        failure = single_send_failure(event)
                        raise YuanbaoWebError(
                            f"{failure.reason} HTTP {failure.http_status}",
                            status_code=failure.http_status, code=failure.reason,
                        )
                    raise YuanbaoWebError(msg, status_code=status, code=code)
                if typ in ("delta", "reasoning", "done", "meta"):
                    if typ == "done":
                        terminal_seen = True
                        if event.get("stopped") is True:
                            raise YuanbaoWebError(
                                "元宝请求已取消", status_code=499, code="request_cancelled"
                            )
                        raise_if_cancelled()
                        done_seen = True
                    yield typ, event
                    if typ == "done":
                        break
            if not done_seen:
                raise YuanbaoWebError(
                    "元宝中继流在 done 终止事件前结束",
                    status_code=502, code="upstream_incomplete",
                )
        finally:
            # A disconnected consumer must stop its own page request before the
            # socket is closed; closing an SSE reader alone does not abort fetch.
            if not terminal_seen:
                with self._request_lock:
                    stop_requested = request_id in self._abort_requested
                # The stop POST can still be waiting for its reply. Do not issue
                # a second POST (or wait for that reply) from stream cleanup.
                if not stop_requested:
                    self.abort(request_id)
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
            release_request()

    def abort(self, request_id: str, *, timeout_s: float = 2.0) -> dict:
        with self._request_lock:
            active = self._active_requests.get(request_id)
            if active is None:
                active = next(
                    (item for item in self._active_requests.values() if item[0] == request_id),
                    None,
                )
            if active is not None:
                request_id, port = active
            else:
                port = self._relay_port
            cached = self._abort_results.get(request_id)
            if cached is not None:
                return dict(cached)
            if active is not None:
                # Latch local intent before any stop I/O: the page can emit its
                # stopped terminal frame before the HTTP stop reply arrives.
                # The return value below still reports the actual remote result.
                self._abort_requested.add(request_id)
        if not port:
            return {"ok": False, "status": "unknown_request", "request_id": request_id}
        token = self._relay_token()
        if not token:
            return {"ok": False, "status": "error", "request_id": request_id}
        raw = json.dumps({"req_id": request_id}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/stop", data=raw, method="POST",
            headers={"Content-Type": "application/json", "X-Relay-Token": token},
        )
        try:
            with urllib.request.urlopen(req, timeout=max(0.2, float(timeout_s))) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
            result = {
                "ok": bool(data.get("ok")),
                "status": str(data.get("status") or ("stopped" if data.get("ok") else "error")),
                "request_id": request_id,
            }
            if active is not None and result["status"] in ("stopped", "already_done"):
                with self._request_lock:
                    if active in self._active_requests.values():
                        self._abort_results[request_id] = dict(result)
            return result
        except urllib.error.HTTPError as exc:
            status = "unknown_request" if exc.code == 404 else "error"
            exc.close()
            return {"ok": False, "status": status, "request_id": request_id}
        except Exception:  # noqa: BLE001
            return {"ok": False, "status": "error", "request_id": request_id}

    def risk_stats(self) -> dict:
        return {}

    def close(self) -> None:
        self._closed = True
        with self._request_lock:
            requests = [request_id for request_id, _ in self._active_requests.values()]
        for request_id in requests:
            self.abort(request_id)
        self._relay_port = 0

    # ── 工具约束与一次修复（流式/非流式共用） ───────────
    @staticmethod
    def _validate_tool_choice(payload: dict, tools: list) -> str:
        if not tool_bridge.is_forced_tool_choice(payload):
            return ""
        choice = payload.get("tool_choice")
        name = ""
        if isinstance(choice, dict):
            fn = choice.get("function")
            name = fn.get("name") if isinstance(fn, dict) else ""
            if not isinstance(name, str) or not name or name not in tool_bridge.tool_names(tools):
                raise YuanbaoWebError(
                    "指定工具不在当前工具清单中", status_code=400, code="invalid_tool_choice"
                )
        if not tools:
            raise YuanbaoWebError(
                "tool_choice 要求调用工具，但工具清单为空",
                status_code=400, code="invalid_tool_choice",
            )
        return name

    def _tool_completion(self, payload: dict, tools: list):
        """Hold attempts until the exact tool choice and required args validate.

        A repair is a new relay request, not a network retry or account failover.
        It retains the complete original history and appends the actual rejected
        reply and corrective hint. Never expose a rejected call to the executor.
        """
        selected = self._validate_tool_choice(payload, tools)
        profile = default_profile(PROVIDER)
        root_id = str(payload.get("_wapi_request_id") or "").strip() or uuid.uuid4().hex
        current = dict(payload, _wapi_request_id=root_id)
        current["_wapi_conv_key"] = str(payload.get("_wapi_conv_key") or "").strip() or uuid.uuid4().hex
        repair_required = False
        repair_code = "tool_choice_unsatisfied"
        for attempt in range(2):
            text = reasoning = ""
            finish = "stop"
            with closing(self._relay_events(current)) as events:
                for typ, event in events:
                    if typ == "delta":
                        text += str(event.get("content") or "")
                    elif typ == "reasoning":
                        reasoning += str(event.get("content") or "")
                    elif typ == "done":
                        finish = str(event.get("finish") or "stop")
            pipe = ToolPipeline(
                profile, tools=tools, tool_choice=payload.get("tool_choice"),
                messages=[m for m in (current.get("messages") or []) if isinstance(m, dict)],
            )
            result = pipe.finish(text)
            if payload.get("_wapi_single_send"):
                tool_bridge.validate_single_send_calls(
                    payload, tools, result.calls, truncated=finish == "length",
                    invalid="<tool_call>" in text or "<<<TOOL_CALL>>>" in text,
                )
                return result, text, reasoning, finish
            hint = ""
            code = repair_code
            if result.retry_hint or result.incomplete:
                hint = result.retry_hint or tool_bridge.incomplete_hint(result.incomplete)
                code = "tool_arguments_incomplete"
            elif selected and (not result.calls or not all(
                call.get("function", {}).get("name") == selected for call in result.calls
            )):
                hint = f"本轮必须调用指定工具 {selected}，不得调用其他工具或直接用文字回答。"
                code = "tool_choice_unsatisfied"
            elif not result.calls and (tool_bridge.is_forced_tool_choice(payload) or repair_required):
                hint = tool_bridge.required_nudge(tag=profile.tag, marker=profile.marker)
            if not hint:
                return result, text, reasoning, finish
            if attempt:
                raise YuanbaoWebError(
                    "元宝工具调用校验失败：重试一次后仍未满足工具选择或必填参数要求",
                    status_code=502, code=code,
                )
            repair_required = True
            repair_code = code
            current = dict(current)
            current["_wapi_request_id"] = f"{root_id}:tool-retry-1"
            current["_wapi_parent_request_id"] = root_id
            current["messages"] = list(current.get("messages") or []) + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": hint},
            ]

    # ── 非流式 ───────────────────────────────────────────
    def chat_completion(self, payload: dict) -> dict:
        single = bool(payload.get("_wapi_single_send"))
        model = str(payload.get("model") or self.config.default_model or "")
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        tools = _active_tools(payload)
        self._validate_tool_choice(payload, tools)
        text = ""
        reasoning = ""
        finish = "stop"
        calls: list = []
        if tools:
            res, text, reasoning, finish = self._tool_completion(payload, tools)
            calls = res.calls
            content = None if calls else res.content
        else:
            with closing(self._relay_events(payload)) as events:
                for typ, event in events:
                    if typ == "delta":
                        text += str(event.get("content") or "")
                    elif typ == "reasoning":
                        reasoning += str(event.get("content") or "")
                    elif typ == "done":
                        finish = str(event.get("finish") or "stop")
            content = text
        if calls:
            message = {
                "role": "assistant",
                "content": None,
                "reasoning_content": reasoning or None,
                "tool_calls": calls,
            }
            finish_reason = "tool_calls"
        else:
            content, reasoning = reasoning_bridge.finalize_reasoning(
                content or "", reasoning,
                legacy=not single and self.config.legacy_reasoning_in_content,
                allow_promote=not single and not tools,
            )
            message = {
                "role": "assistant",
                "content": content or "",
                "reasoning_content": reasoning or None,
            }
            finish_reason = "length" if finish == "length" else "stop"
        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }],
            "usage": _usage(payload, text, reasoning),
        }

    # ── 流式 ─────────────────────────────────────────────
    def stream_chat_completion(self, payload: dict):
        single = bool(payload.get("_wapi_single_send"))
        model = str(payload.get("model") or self.config.default_model or "")
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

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

        tools = _active_tools(payload)
        self._validate_tool_choice(payload, tools)
        if tools:
            res, text, reasoning, finish = self._tool_completion(payload, tools)
            if res.calls:
                if reasoning:
                    if not single and self.config.legacy_reasoning_in_content:
                        yield chunk({"content": f"<think>{reasoning}</think>"})
                    else:
                        yield chunk({"reasoning_content": reasoning})
                if res.content:
                    yield chunk({"content": res.content})
                yield chunk({"tool_calls": [
                    {"index": index, **call} for index, call in enumerate(res.calls)
                ]})
                yield chunk({}, usage=_usage(payload, text, reasoning))
                yield chunk({}, finish="tool_calls")
            else:
                content, reasoning = reasoning_bridge.finalize_reasoning(
                    res.content or "", reasoning,
                    legacy=not single and self.config.legacy_reasoning_in_content, allow_promote=False,
                )
                if reasoning:
                    yield chunk({"reasoning_content": reasoning})
                if content:
                    yield chunk({"content": content})
                yield chunk({}, usage=_usage(payload, text, reasoning))
                yield chunk({}, finish="length" if finish == "length" else "stop")
            yield "data: [DONE]\n\n"
            return

        rs = reasoning_bridge.ReasoningStream(
            legacy=not single and self.config.legacy_reasoning_in_content,
            promote_empty=not single and not tools,
        )
        text_all = ""
        reasoning_all = ""
        finish = "stop"
        with closing(self._relay_events(payload)) as events:
            for typ, event in events:
                if typ == "delta":
                    piece = str(event.get("content") or "")
                    if not piece:
                        continue
                    text_all += piece
                    out_r, out_c = rs.feed("", piece)
                    if out_r:
                        yield chunk({"reasoning_content": out_r})
                    if out_c:
                        yield chunk({"content": out_c})
                elif typ == "reasoning":
                    piece = str(event.get("content") or "")
                    if not piece:
                        continue
                    reasoning_all += piece
                    out_r, out_c = rs.feed(piece, "")
                    if out_r:
                        yield chunk({"reasoning_content": out_r})
                    if out_c:
                        yield chunk({"content": out_c})
                elif typ == "done":
                    finish = str(event.get("finish") or "stop")
        out_r, out_c = rs.finish()
        if out_r:
            yield chunk({"reasoning_content": out_r})
        if out_c:
            yield chunk({"content": out_c})
        yield chunk({}, usage=_usage(payload, text_all, reasoning_all))
        yield chunk({}, finish="length" if finish == "length" else "stop")
        yield "data: [DONE]\n\n"


__all__ = ["PROVIDER", "YuanbaoWebClient", "YuanbaoWebError"]
