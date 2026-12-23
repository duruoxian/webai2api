"""OpenAI 兼容网关：/v1/chat/completions、/v1/models。

流程：
  1. 校验客户端 API Key（sk-...）
  2. 按 model 选对应 provider 的可用账号（或请求头指定 account_id）
  3. 调对应客户端（流式/非流式）
  4. 从结果提取 token 用量，写库

注意：客户端是同步阻塞实现，必须放到线程里执行，
否则会阻塞 asyncio 事件循环，导致并发请求全部卡住。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
from codecs import getincrementaldecoder
from collections import OrderedDict
from logging import Logger
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from .providers import DEFAULT_MODEL, PROVIDER_META, ProviderRegistry, infer_provider
from .store import Store
from .stream_terminal import (
    OpenAITerminalGuard, count_terminal,
    split_sse_events as _split_sse_events,
)

router = APIRouter()

# /v1 请求体上限：request.json() 无界读入内存，本机异常进程可以一 POST
# 打爆网关（中继层已有同类上限；历史对话超长的合法请求远够用）
MAX_BODY_BYTES = 32 * 1024 * 1024

# _take_until_content 的心跳帧独立预算（≈10 分钟的每秒心跳）：防心跳-only
# 的挂死流在线程池里无限循环（见函数 docstring）
_KEEPALIVE_BUDGET = 600


def _fresh_router() -> "APIRouter":
    """每次 build_app 都用全新 router：模块级单例在多个 app 实例共存时
    （测试/热重载）会让旧路由的闭包捕获旧 registry，先注册先匹配，
    新 app 的请求全部落到旧闭包上（测试实测的 pick 泄漏）。"""
    return APIRouter()


def _clean_key(raw: str) -> str:
    """容忍客户端常见的多余格式：引号、重复 Bearer、首尾空白。"""
    v = (raw or "").strip()
    for _ in range(3):
        v = v.strip().strip('"').strip("'").strip()
        if v.lower().startswith("bearer "):
            v = v[7:].strip()
            continue
        break
    return v


def _extract_api_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return _clean_key(auth[7:])
    for name in ("x-api-key", "api-key"):
        value = request.headers.get(name, "")
        if value:
            return _clean_key(value)
    return ""


def _mask_key(value: str) -> str:
    if not value:
        return "(empty)"
    if len(value) <= 12:
        # 短值同样不能原样进日志（截断/异常 key 会全量暴露）
        return f"(len={len(value)})"
    return f"{value[:8]}...{value[-4:]} (len={len(value)})"


def _err_code(exc: Exception | None) -> str:
    if exc is None:
        return ""
    text = str(exc)
    m = re.search(r"\b(4\d\d|5\d\d)\b", text)
    if m:
        return m.group(1)
    low = text.lower()
    if "timeout" in low or "timed out" in low:
        return "timeout"
    if "token" in low or "登录" in low or "凭证" in low:
        return "auth"
    return type(exc).__name__


def _key_scope(row: dict) -> tuple[set[str], set[str]]:
    """Key 的可用账号 / 可用模型范围（空集合表示不限）。"""
    accounts = {str(a) for a in (row.get("accounts") or []) if str(a).strip()}
    # Nonempty invalid/blank grants stay restrictive, never become unrestricted.
    models = {str(m).strip().lower() for m in (row.get("models") or [])}
    return accounts, models


def _error(status: int, message: str, code: str = "invalid_request_error"):
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": code, "code": code}},
    )


def _valid_function_call(value: Any) -> bool:
    return (isinstance(value, dict)
            and isinstance(value.get("name"), str) and bool(value["name"].strip())
            and isinstance(value.get("arguments", ""), (str, dict)))


def _valid_message_content(content: Any, *, anthropic: bool = False,
                           depth: int = 0) -> bool:
    """Check bridge-consumed shapes, not provider capabilities or full schemas."""
    if isinstance(content, str):
        return True
    if not isinstance(content, list) or depth > 32:
        return False
    for block in content:
        # Historical OpenAI clients also send arrays of plain text parts.
        if isinstance(block, str) and not anthropic:
            continue
        if not isinstance(block, dict):
            return False
        kind = block.get("type")
        if not isinstance(kind, str) or not kind:
            if not anthropic and kind is None and isinstance(
                block.get("text", block.get("content")), str
            ):
                continue
            return False
        if kind == "text" and not isinstance(block.get("text"), str):
            return False
        if kind == "image_url":
            image = block.get("image_url")
            if not (isinstance(image, str) or isinstance(image, dict)
                    and isinstance(image.get("url"), str)):
                return False
        if not anthropic:
            continue
        if kind in {"image", "document"} and not isinstance(block.get("source"), dict):
            return False
        if kind == "tool_use":
            if (not isinstance(block.get("name"), str) or not block["name"].strip()
                    or not isinstance(block.get("input", {}), dict)
                    or not isinstance(block.get("id", ""), str)):
                return False
        if kind == "tool_result":
            if not isinstance(block.get("tool_use_id", ""), str):
                return False
            result = block.get("content")
            if result is not None and not _valid_message_content(
                result, anthropic=True, depth=depth + 1
            ):
                return False
        if kind == "thinking" and not isinstance(block.get("thinking", ""), str):
            return False
    return True


def _messages_error(messages: Any, *, anthropic: bool = False) -> str | None:
    """Reject malformed messages before fingerprinting, account selection or bridging.

    Keep empty text/parts, images, tool history and legacy function messages;
    do not enforce conversation alternation or a provider-specific block allowlist.
    """
    if not isinstance(messages, list) or not messages:
        return "messages 必须为非空消息数组"
    roles = {"user", "assistant"} if anthropic else {
        "system", "developer", "user", "assistant", "tool", "function",
    }
    for index, message in enumerate(messages):
        where = f"messages[{index}]"
        if not isinstance(message, dict):
            return f"{where} 必须为消息对象"
        role = message.get("role")
        if not isinstance(role, str) or role not in roles:
            return f"{where}.role 无效"
        calls = message.get("tool_calls")
        function = message.get("function_call")
        if not anthropic:
            if calls is not None and (not isinstance(calls, list) or any(
                not isinstance(call, dict) or not _valid_function_call(call.get("function"))
                for call in calls
            )):
                return f"{where}.tool_calls 格式错误"
            if function is not None and not _valid_function_call(function):
                return f"{where}.function_call 格式错误"
            if role == "tool" and (not isinstance(message.get("tool_call_id"), str)
                                   or not message["tool_call_id"].strip()):
                return f"{where}.tool_call_id 无效"
            if role == "function" and (not isinstance(message.get("name"), str)
                                       or not message["name"].strip()):
                return f"{where}.name 无效"
        content = message.get("content")
        if content is None and not anthropic and (
            role == "function" or role == "assistant" and (
                calls or function or isinstance(message.get("refusal"), str)
                or isinstance(message.get("reasoning_content"), str)
            )
        ):
            continue
        if not _valid_message_content(content, anthropic=anthropic):
            return f"{where}.content 格式错误"
        if anthropic and isinstance(content, list) and any(
            block.get("type") == "tool_use" and role != "assistant"
            or block.get("type") == "tool_result" and role != "user"
            for block in content
        ):
            return f"{where} 工具内容与 role 不匹配"
    return None


def normalize_reasoning(payload: dict) -> None:
    """把 AI SDK 风格的 reasoning.effort 收敛成适配器读取的 reasoning_effort。

    Magpie 的模型 variants（快速/深度等）可能以 reasoning: {effort} 下发；
    各网页适配器统一读 ``reasoning_effort``。显式字段优先，不被覆盖。
    """
    if str(payload.get("reasoning_effort") or "").strip():
        return
    r = payload.get("reasoning")
    if isinstance(r, dict):
        eff = r.get("effort") or r.get("reasoning_effort")
        if eff:
            payload["reasoning_effort"] = str(eff)


def _friendly_error(exc: Exception) -> tuple[int, str]:
    """把上游异常翻译成中文可读提示。"""
    if _is_code_error(exc):
        # Detailed exceptions belong in server logs, never in client responses.
        return 500, "网关内部错误，请查看服务日志"
    text = str(exc)
    low = text.lower()

    def has(*words: str) -> bool:
        return any(w in low for w in words)

    if has("refresh_token", "refresh token", "40102", "token 已过期", "重新登录"):
        return 401, "账号凭证已失效，请到面板重新登录该账号"
    if has("401", "unauthorized", "authentication"):
        return 401, "账号未登录或登录已过期，请到面板重新登录"
    if has("403", "forbidden", "risk", "风控", "verify"):
        return 403, "账号被上游风控拦截，请稍后再试或更换账号"
    if has("429", "rate limit", "too many", "限流", "频繁"):
        return 429, "请求过于频繁，已被上游限流，请稍后重试"
    if has("timeout", "timed out", "超时"):
        return 504, "上游响应超时，请重试或换用其他模型"
    if has("connection", "connect", "network", "网络", "unreachable", "ssl", "握手"):
        return 503, "无法连接上游服务，请检查网络后重试"
    if has("余额", "quota", "insufficient", "额度"):
        return 402, "账号额度不足"
    if has("content", "sensitive", "审核", "违规"):
        return 400, "内容被上游审核拦截，请调整提问后重试"
    return 502, "上游服务异常，请稍后重试"


def _estimate_tokens(text: str) -> int:
    """中文约 1.5 字/token，其余约 4 字符/token。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk / 1.5 + other / 4))


def _messages_text(payload: dict) -> str:
    msgs = payload.get("messages") or []
    return "".join(
        _msg_text(m.get("content")) if isinstance(m, dict) else "" for m in msgs
    )


def _estimate_prompt(payload: dict) -> int:
    """上游没返回 usage 时，按 messages 估算输入 token。"""
    return _estimate_tokens(_messages_text(payload))


def _estimate_completion(payload: dict, text: str = "") -> int:
    """上游没返回 usage 时，按实际输出估算 completion；没有输出再退回 max_tokens 的一半。

    注意：reasoner 的 reasoning_content 也是真实计费输出，必须计入，
    否则取消/断流记录会严重低估。
    """
    if text:
        return _estimate_tokens(text)
    try:
        return max(1, int(payload.get("max_tokens") or 0) // 2)
    except Exception:
        return 0


def _usage_tokens_from_openai(resp: dict) -> tuple[int, int, int]:
    """从上游 usage 取数；缺 completion 时用 DeepSeek 的
    completion_tokens_details.reasoning_tokens 兜底（思考 + 正文都是计费输出）。"""
    u = resp.get("usage") or {}
    p = int(u.get("prompt_tokens") or 0)
    c = int(u.get("completion_tokens") or 0)
    if not c:
        det = u.get("completion_tokens_details") or {}
        try:
            c = int(det.get("reasoning_tokens") or 0)
        except Exception:
            c = 0
    t = int(u.get("total_tokens") or (p + c))
    return p, c, t


def _response_text(resp: dict) -> str:
    """从非流式响应里拼出输出文本（用于估算 completion）。"""
    out = []
    for ch in resp.get("choices") or []:
        msg = ch.get("message") or {}
        out.append(str(msg.get("content") or ""))
        out.append(str(msg.get("reasoning_content") or ""))
    return "".join(out)


def _is_code_error(exc: Exception | None) -> bool:
    """网关/适配器自身的代码级异常（不是账号或上游的问题）。

    这类错误换任何账号都会原样复现：冷却账号只会把整个池子冻住
    （UnboundLocalError 级 bug 一次冻一个号），换号重试也纯属浪费——
    正确做法是立即失败并把真实异常透给客户端。
    """
    return isinstance(
        exc,
        (
            NameError,
            UnboundLocalError,
            AttributeError,
            TypeError,
            KeyError,
            IndexError,
            RecursionError,
            ZeroDivisionError,
            NotImplementedError,
        ),
    )


def _classify_error(exc: Exception | None) -> str:
    """把上游异常分类，决定「换号 / 冷却 / 直接失败」。"""
    if exc is None:
        return "unknown"
    if _is_code_error(exc):
        return "internal"
    text = str(exc)
    low = text.lower()

    def has(*words: str) -> bool:
        return any(w in low for w in words)

    if has("429", "rate limit", "too many", "限流", "频繁"):
        return "rate"
    if has(
        "封禁",
        "被封",
        "封号",
        "封停",
        "账号已被限制",
        "账号异常",
        "banned",
        "suspended",
    ):
        return "banned"
    if re.search(r"\b401\b", text) or has(
        "unauthorized",
        "authorization failed",
        "40003",
        "refresh_token",
        "40102",
        "token 已过期",
        "token expired",
        "invalid token",
        "access token",
        "登录",
        "凭证",
    ):
        return "auth"
    if has("content", "sensitive", "审核", "违规"):
        return "content"
    if has(
        "timeout",
        "timed out",
        "超时",
        "connection",
        "connect",
        "network",
        "网络",
        "unreachable",
        "ssl",
        "握手",
    ):
        return "network"
    if re.search(r"\b5\d\d\b", text):
        return "server"
    return "unknown"


def _apply_failure(registry: ProviderRegistry, ac, exc: Exception) -> str:
    """按错误类型更新账号状态，返回分类结果。"""
    kind = _classify_error(exc)
    if kind == "internal":
        # 代码级 bug：不是账号的错，冷却只会把池子冻住；记 error 级日志
        # 便于夜里第一时间发现（warning 会被淹没）。
        logger = getattr(registry, "logger", None)
        if logger is not None:
            logger.error(
                "网关内部错误（非账号/上游问题，不冷却不换号）: %s: %s",
                type(exc).__name__,
                exc,
            )
        return kind
    if kind == "auth":
        registry.note_auth_failure(ac.account["id"])
        ac.mark_bad(600, exc=exc)
    elif kind == "rate":
        registry.note_auth_ok(ac.account["id"])
        ac.mark_bad(exc=exc)
    elif kind == "banned":
        # 封禁类：mark_bad 内部按关键词给 7 天长冷却；不计 auth 失败
        # （note_auth_failure 可能把账号在库里误禁用，封禁应保持可观察）
        ac.mark_bad(exc=exc)
    elif kind == "content":
        ac.mark_ok()
    else:
        registry.note_auth_ok(ac.account["id"])
        ac.mark_bad(30, exc=exc)
    return kind


# ── 会话粘性：同一段对话尽量固定在同一账号，避免会话缓存失效 ──
_STICKY_MAX = 2000
_STICKY_TTL = 6 * 3600
_STICKY: "OrderedDict[str, tuple[str, float]]" = OrderedDict()
_STICKY_LOCK = threading.Lock()


def _msg_text(content: Any) -> str:
    """把 message.content 规整成纯文本（兼容 OpenAI 的多段 content 数组）。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for seg in content:
            if isinstance(seg, str):
                parts.append(seg)
            elif isinstance(seg, dict):
                txt = seg.get("text")
                if txt is None and isinstance(seg.get("content"), str):
                    txt = seg.get("content")
                if txt is not None:
                    parts.append(str(txt))
        return "\n".join(parts)
    return str(content)


def _conv_key(payload: dict, key_id: str, ignore_assistant: bool = False) -> str:
    """用「Key + 模型 + 第一条 user + 第一条 assistant 文本」做指纹。

    跳过所有 system 消息：客户端（如 opencode）每轮的 system 内容可能变化，
    若计入指纹会让账号粘性失效、会话缓存跨账号 miss。

    ignore_assistant=True 忽略首条 assistant（tool_calls 与文本都跳过），
    得到「无 assistant」变体键——首轮请求还没有 assistant，粘性存的就是
    这个键；第 2 轮客户端回传首轮回复后键变了，精确查必 miss，用变体键
    兜底让粘性跨过 1→2 轮过渡（2026-11-01 实测 GLM 双健康号严格交替换号）。
    """
    msgs = payload.get("messages") or []
    first_user = ""
    first_assistant = ""
    asst_seen = False
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "system" or role == "tool":
            continue
        if m.get("tool_calls"):
            # 工具调用轮同样要计入指纹：assistant.content 为 null 时若跳过，
            # 工具轮与首轮算出同一个 key，上游会新建会话、丢掉工具结果。
            if not asst_seen and not ignore_assistant:
                # 签名含参数摘要（解析后规范化序列化，空白/键序免疫）：
                # 只记工具名会让「首条 user 相同+同名工具、参数不同」的两个
                # 会话粘到同一账号（2026-11-01 审计 GW-3）
                def _call_sig(c: Any) -> str:
                    fn = (c.get("function") or {}) if isinstance(c, dict) else {}
                    raw = fn.get("arguments")
                    try:
                        norm = json.dumps(
                            json.loads(raw) if isinstance(raw, str) else raw,
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    except Exception:
                        norm = str(raw or "")
                    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
                    return f"{fn.get('name') or ''}:{digest}"

                first_assistant = "tool_call:" + ",".join(
                    _call_sig(c) for c in m["tool_calls"]
                )
                asst_seen = True
            if first_user:
                break
            continue
        text = _msg_text(m.get("content"))
        if role == "user" and not first_user:
            first_user = text[:2000]
        elif role == "assistant" and not asst_seen and not ignore_assistant:
            first_assistant = text[:500]
            asst_seen = True
        if first_user and asst_seen:
            break
    raw = json.dumps(
        [key_id, payload.get("model"), first_user, first_assistant], ensure_ascii=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _sticky_get(ck: str) -> str:
    if not ck:
        return ""
    with _STICKY_LOCK:
        item = _STICKY.get(ck)
        if not item:
            return ""
        aid, ts = item
        if time.time() - ts > _STICKY_TTL:
            _STICKY.pop(ck, None)
            return ""
        _STICKY.move_to_end(ck)
        return aid


def _sticky_set(ck: str, account_id: str) -> None:
    if not ck:
        return
    with _STICKY_LOCK:
        _STICKY[ck] = (account_id, time.time())
        _STICKY.move_to_end(ck)
        while len(_STICKY) > _STICKY_MAX:
            _STICKY.popitem(last=False)


MAX_ACCOUNT_TRIES = 5


class _SSEEventBuffer:
    """Inspect complete events without rewriting chunks forwarded to the caller."""

    def __init__(self) -> None:
        self._buffer = ""
        self._decoder = getincrementaldecoder("utf-8")("replace")

    def feed(self, chunk: str | bytes, *, final: bool = False) -> list[str]:
        if isinstance(chunk, bytes):
            text = self._decoder.decode(chunk, final=final)
        else:
            text = str(chunk)
            if final:
                text += self._decoder.decode(b"", final=True)
        self._buffer += text.replace("\r\n", "\n").replace("\r", "\n")
        events: list[str] = []
        while "\n\n" in self._buffer:
            block, self._buffer = self._buffer.split("\n\n", 1)
            events.extend(_split_sse_events(block))
        if final and self._buffer:
            events.extend(_split_sse_events(self._buffer))
            self._buffer = ""
        return events


def create_gateway_router(
    store: Store, registry: ProviderRegistry, logger: Logger
) -> APIRouter:
    router = _fresh_router()

    @router.get("/v1/models")
    async def list_models(request: Request):
        key = _extract_api_key(request)
        row = await run_in_threadpool(store.find_key, key) if key else None
        if not key or not row:
            logger.warning(
                "鉴权失败 path=/v1/models key=%s auth=%s ua=%s",
                _mask_key(key),
                _mask_key(request.headers.get("authorization", "")),
                (request.headers.get("user-agent") or "")[:120],
            )
            return _error(401, "缺少或无效的 API Key", "authentication_error")
        if not row.get("enabled"):
            return _error(403, "该 API Key 已被禁用", "permission_error")
        catalog = await run_in_threadpool(registry.model_catalog)
        _, allowed_models = _key_scope(row)
        if allowed_models:
            catalog = [
                m
                for m in catalog
                if str(m.get("id", "")).strip().lower() in allowed_models
            ]
        return {"object": "list", "data": catalog}

    async def _authenticate(request: Request):
        key = _extract_api_key(request)
        key_row = await run_in_threadpool(store.find_key, key) if key else None
        if not key_row:
            logger.warning(
                "鉴权失败 path=%s key=%s auth=%s api-key=%s ua=%s",
                request.url.path,
                _mask_key(key),
                _mask_key(request.headers.get("authorization", "")),
                _mask_key(
                    request.headers.get("x-api-key", "")
                    or request.headers.get("api-key", "")
                ),
                (request.headers.get("user-agent") or "")[:120],
            )
            return _error(401, "缺少或无效的 API Key", "authentication_error")
        if not key_row.get("enabled"):
            return _error(403, "该 API Key 已被禁用", "permission_error")
        return key_row

    async def _chat_core(request: Request, internal: dict | None = None, *,
                         authenticated_key: dict | None = None):
        """Reuse an in-memory translated payload, never rewrite Request body caches."""
        key_row = authenticated_key if authenticated_key is not None else await _authenticate(request)
        if isinstance(key_row, JSONResponse):
            return key_row

        if internal is None:
            # 体积检查必须先于读 body：request.json() 会全量进内存
            cl = request.headers.get("content-length") or ""
            try:
                if cl and int(cl) > MAX_BODY_BYTES:
                    return _error(413, f"请求体过大（上限 {MAX_BODY_BYTES // 1048576}MB）",
                                  "request_too_large")
            except ValueError:
                pass
        try:
            payload = dict(internal) if internal is not None else await request.json()
        except Exception:
            return _error(400, "请求体不是合法 JSON")
        if not isinstance(payload, dict):
            return _error(400, "请求体格式错误")
        message_error = _messages_error(payload.get("messages"))
        if message_error:
            return _error(400, message_error)

        normalize_reasoning(payload)
        model = payload.get("model") or DEFAULT_MODEL
        stream = bool(payload.get("stream"))
        # 内部字段（下划线前缀）：仅本进程使用，translator 白名单取字段不会转发到上游。
        payload["_wapi_key_id"] = key_row["id"]

        allowed_accs, allowed_models = _key_scope(key_row)
        if allowed_models and str(model).strip().lower() not in allowed_models:
            return _error(403, f"该 API Key 无权使用模型 {model}", "permission_error")

        started = time.perf_counter()
        want_acc = request.headers.get("x-account-id", "").strip()
        if want_acc and allowed_accs and want_acc not in allowed_accs:
            return _error(403, "该 API Key 无权使用指定账号", "permission_error")
        conv = _conv_key(payload, key_row["id"])
        sticky = ""
        if not want_acc:
            sticky = _sticky_get(conv)
            if not sticky:
                # 首轮请求没有 assistant，粘性存的是「无 assistant」键；第 2 轮
                # 客户端回传首轮回复后键就变了，精确查必 miss → 多账号池轮询
                # 换号 → 适配器会话缓存永远跨号 miss（GLM 双健康号实测每轮
                # 都新建上游会话、全量压平重发）。回退查「无 assistant」变体
                # 键，粘性跨过 1→2 轮过渡；第 2 轮成功后按回传键重设粘性，
                # 第 3 轮起精确命中。
                sticky = _sticky_get(
                    _conv_key(payload, key_row["id"], ignore_assistant=True)
                )
        try:
            ac = (
                registry.pick_by_id(want_acc)
                if want_acc
                else registry.pick(
                    model, allowed=allowed_accs or None, prefer=sticky or None
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("选号失败: %s", exc)
            return _error(500, "内部错误：账号池异常", "internal_error")
        if ac is None:
            # 供应商平台级停用：pick() 对停用平台吞掉 ProviderDisabledError
            # 返回 None 走到这里；先于冷却检查给出可行动的提示，避免误报
            # 「账号都在冷却中」。x-account-id 显式点名（pick_by_id）不走
            # pool_for_model，不受停用限制（专家逃生门）。
            prov_now = infer_provider(model)
            if prov_now in registry.disabled_providers():
                disp = PROVIDER_META.get(prov_now, (prov_now, ""))[0]
                return _error(
                    503, f"「{disp}」已在供应商处停用，可在面板重新开启",
                    "unavailable",
                )
            cds = registry.cooldowns()
            wait = max(cds.values()) if cds else 0
            if wait:
                secs = int(wait)
                hint = (
                    f"约 {max(1, secs // 60)} 分钟后"
                    if secs >= 60
                    else f"约 {max(1, secs)} 秒后"
                )
                return _error(
                    429,
                    f"上游限流，账号冷却中，{hint}自动恢复；也可先换用其他模型",
                    "rate_limit_error",
                )
            # 有账号但全部过期/停用：直接说“重新登录”，别让用户以为是没加油。
            try:
                owned = store.list_accounts(prov_now)
            except Exception:  # noqa: BLE001
                owned = []
            if owned and not any(
                int(a.get("enabled", 1) or 0) != 0
                and (a.get("auth_token") or a.get("cookie"))
                and (a.get("health") or "ok") != "expired"
                for a in owned
            ):
                disp = PROVIDER_META.get(prov_now, (prov_now, ""))[0]
                return _error(
                    401,
                    f"「{disp}」登录已失效或账号已停用，请在 Magpie 里重新登录该账号",
                    "authentication_error",
                )
            msg = (
                "该 Key 绑定的账号暂无可用，请检查账号状态"
                if allowed_accs
                else "没有可用的账号，请先在面板添加并启用账号"
            )
            return _error(503, msg, "unavailable")

        try:
            await run_in_threadpool(store.touch_key, key_row["id"])
        except Exception as exc:  # noqa: BLE001
            # 记账性操作失败不该挡对话（此前直接 500，SQLite busy 时用户
            # 侧偶发「状态更新失败」）：记日志继续走请求（2026-11-02 审查）
            logger.warning("touch_key 失败（不影响本次请求）: %s", exc)
        base = dict(
            api_key_id=key_row["id"],
            api_key_name=key_row["name"],
            account_id=ac.account["id"],
            account_name=ac.account["name"],
            provider=ac.account["provider"],
            model=model,
        )

        if not stream:
            resp = None
            last_exc: Exception | None = None
            tried: set[str] = set()
            for attempt in range(MAX_ACCOUNT_TRIES):
                try:
                    resp = await run_in_threadpool(ac.client.chat_completion, payload)
                    ac.mark_ok()
                    registry.note_auth_ok(ac.account["id"])
                    _sticky_set(conv, ac.account["id"])
                    break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    logger.warning(
                        "非流式请求失败(账号 %s, 第%d次): %s",
                        ac.account["name"],
                        attempt + 1,
                        exc,
                    )
                    kind = _apply_failure(registry, ac, exc)
                    # 内容审核：换号也没用，直接返回。
                    # internal（代码级 bug）：换号照样复现，立即失败把真实
                    # 异常透给客户端，也不冷却账号（2026-11-01 审计）。
                    # auth 不能 break（2026-10-29 冒烟实测抓到）：多账号池里
                    # 各号凭证独立，A 号 token 过期不代表 B 号也死了——
                    # 撞上死号要排除它换下一个，本次请求才能救回来；
                    # note_auth_failure 的连续两次自动停用仍然生效。
                    if want_acc or kind in ("content", "internal"):
                        break
                    tried.add(ac.account["id"])
                    nxt = registry.pick(
                        model, exclude=tried, allowed=allowed_accs or None
                    )
                    if nxt is None:
                        if attempt + 1 >= MAX_ACCOUNT_TRIES:
                            break
                        # 没有别的账号：只有网络/5xx 才值得原地重试
                        if kind not in ("network", "server"):
                            break
                        await asyncio.sleep(min(2**attempt, 8))
                        continue
                    ac = nxt
                    base.update(
                        account_id=ac.account["id"],
                        account_name=ac.account["name"],
                        provider=ac.account["provider"],
                    )
            if resp is None:
                try:
                    await run_in_threadpool(
                        store.log_usage,
                        status=f"error:{type(last_exc).__name__}",
                        **base,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        error_code=_err_code(last_exc),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("失败路径记账异常（不影响错误响应）: %s", exc)
                code, msg = (
                    _friendly_error(last_exc) if last_exc else (502, "上游服务异常")
                )
                return _error(code, msg, "upstream_error")
            p, c, t = _usage_tokens_from_openai(resp)
            if not p:
                p = _estimate_prompt(payload)
            if not c:
                c = _estimate_completion(payload, _response_text(resp))
            if not t:
                t = p + c
            # P0 埋点：上游正常结束但正文/思考/调用全空 → 记 empty_response，
            # 攒「没输出」的发生率数据（客户端层已带弃会话重试，这里是重试仍空）
            msg0 = (resp.get("choices") or [{}])[0].get("message") or {}
            empty_hit = not (
                (msg0.get("content") or "").strip()
                or (msg0.get("reasoning_content") or "").strip()
                or msg0.get("tool_calls")
            )
            try:
                await run_in_threadpool(
                    store.log_usage,
                    prompt_tokens=p,
                    completion_tokens=c,
                    total_tokens=t,
                    **base,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    error_code="empty_response" if empty_hit else "",
                )
            except Exception as exc:  # noqa: BLE001
                # 对话已成功、token 已消耗：记账失败绝不能把 200 变成 500
                #（客户端会重试导致双倍消耗；2026-11-02 审查）
                logger.warning("非流式记账失败（响应正常返回）: %s", exc)
            return JSONResponse(resp)

        # ── 流式 ──
        # 先在异步上下文里尝试拿到第一块数据，成功后再开始吐流；
        # 这样上游失败时可以换账号重试（而不是已经 200 了才发现失败）。
        # ttft 从这里单独起算；latency 仍用链路起点 started（含鉴权/选号）。
        t_pick = time.perf_counter()
        first_chunk, ac, base, stream_last_exc = await _stream_with_retry(
            registry,
            store,
            payload,
            model,
            ac,
            base,
            want_acc,
            allowed_accs or None,
            logger,
            conv,
        )
        ttft_ms = int((time.perf_counter() - t_pick) * 1000)
        if first_chunk is None:
            # 对齐非流式路径：全部账号失败也要记 usage_log，否则面板的
            # 流式失败统计整段缺失（2026-10-30 审计 P2-4）。
            # 记账失败不能吞掉友好错误响应（2026-11-02 复审补齐：这是
            # 全文件最后一处未包护栏的记账调用）
            try:
                await run_in_threadpool(
                    store.log_usage,
                    status=f"error:{type(stream_last_exc).__name__}"
                    if stream_last_exc
                    else "error:RuntimeError",
                    **base,
                    latency_ms=int((time.perf_counter() - t_pick) * 1000),
                    error_code=_err_code(stream_last_exc)
                    if stream_last_exc
                    else "all_accounts_failed",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("流式全失败路径记账异常: %s", exc)
            code, msg = (
                _friendly_error(stream_last_exc)
                if stream_last_exc
                else (502, "所有可用账号均请求失败，请稍后重试")
            )
            return _error(code, msg, "upstream_error")

        async def gen():
            guard = OpenAITerminalGuard(provider=base["provider"], model=str(model))
            sse_events = _SSEEventBuffer()
            normal_eof = False
            prompt_t = completion_t = total_t = 0
            status = "ok"
            out_parts: list[str] = []
            last_finish = ""
            stream_err = ""  # 流内错误块（前缀成功后无法重试，只记账）
            aq: "asyncio.Queue" = asyncio.Queue()
            loop = asyncio.get_event_loop()
            _DONE = object()
            cancelled = threading.Event()

            def _push(item):
                try:
                    loop.call_soon_threadsafe(aq.put_nowait, item)
                except RuntimeError:
                    pass

            def _producer():
                # 继续消费「已经拿到前缀」的那个流（不要重新发起请求）。
                try:
                    for chunk in first_chunk:
                        if cancelled.is_set():
                            break
                        _push(chunk)
                except Exception as exc:  # noqa: BLE001
                    _push(("error", exc))
                finally:
                    # 客户端断开时在这里关闭上游流（必须由迭代线程自己关）
                    close = getattr(first_chunk, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass
                    _push(_DONE)

            def _observe_events(events):
                nonlocal prompt_t, completion_t, total_t, status, stream_err, last_finish
                for event in events:
                    was_done = bool(guard.done_seen)
                    guard.observe(event + "\n\n", final=False)
                    body = event[5:].strip()
                    try:
                        obj = json.loads(body) if body and body != "[DONE]" else None
                    except Exception:
                        obj = None
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("error") and not was_done:
                        emsg = _error_of_event(event) or "上游流内错误"
                        if not stream_err:
                            _apply_failure(registry, ac, RuntimeError(emsg))
                        status = "error:upstream_stream"
                        stream_err = emsg[:120]
                        logger.warning("流内上游错误块")
                    usage = obj.get("usage")
                    if isinstance(usage, dict) and usage:
                        prompt_t = int(usage.get("prompt_tokens") or prompt_t)
                        completion_t = int(usage.get("completion_tokens") or completion_t)
                        total_t = int(usage.get("total_tokens") or total_t)
                    else:
                        for choice in obj.get("choices") or []:
                            delta = choice.get("delta") or {}
                            piece = delta.get("content") or delta.get("reasoning_content") or ""
                            if piece and len(out_parts) < 200000:
                                out_parts.append(str(piece))
                            if choice.get("finish_reason"):
                                last_finish = str(choice["finish_reason"])

            threading.Thread(target=_producer, daemon=True).start()
            try:
                while True:
                    item = await aq.get()
                    if item is _DONE:
                        normal_eof = True
                        _observe_events(sse_events.feed("", final=True))
                        break
                    if isinstance(item, tuple):
                        _observe_events(sse_events.feed("", final=True))
                        guard.observe("", final=True)
                        if guard.terminated:
                            if not stream_err:
                                status = "error:post_done"
                            logger.warning("terminal.post_done_exception provider=%s model=%s", base["provider"], model)
                            break
                        status = f"error:{type(item[1]).__name__}"
                        logger.warning("流式请求失败: %s", item[1])
                        _apply_failure(registry, ac, item[1])
                        _, msg = _friendly_error(item[1])
                        for tail in guard.at_error(msg):
                            yield tail
                        break
                    if item:
                        _observe_events(sse_events.feed(item))
                    yield item
                if normal_eof:
                    for tail in guard.at_eof():
                        yield tail
            except (asyncio.CancelledError, GeneratorExit):
                # 客户端断开：通知上游线程停止拉取，避免继续消耗额度。
                # 两条断开路径都要接：任务被取消时在 await 点抛 CancelledError；
                # 取消落在 yield 点时生成器由 aclose() 收尾、抛的是
                # GeneratorExit——此前只捕前者，断开没被发现，producer 会把
                # 上游流拉完（白耗额度）且 status 记成 ok（2026-11-02 审查）。
                cancelled.set()
                status = "cancelled"
                raise
            finally:
                # 上游没给 usage 时用估算兜底，保证面板/客户端都有数
                if not prompt_t:
                    prompt_t = _estimate_prompt(payload)
                if not completion_t:
                    completion_t = _estimate_completion(payload, "".join(out_parts))
                if not total_t:
                    total_t = prompt_t + completion_t
                # P0 埋点：finish=stop 且全文/思考零字节 → empty_response
                # （工具调用轮 finish=tool_calls 不算空；客户端层已带重试，
                # 这里记的是「重试后仍空」）
                if status == "error:upstream_stream":
                    err = stream_err[:120] or "upstream_stream"
                elif status == "ok":
                    err = (
                        "empty_response"
                        if (not out_parts and last_finish == "stop")
                        else ""
                    )
                elif status == "cancelled":
                    err = "cancelled"
                else:
                    err = "upstream"
                _log = dict(
                    prompt_tokens=prompt_t,
                    completion_tokens=completion_t,
                    total_tokens=total_t,
                    status=status,
                    **base,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    first_token_ms=ttft_ms,
                    error_code=err,
                )
                if status == "cancelled":
                    # 任务已被取消，不能再 await，交给后台线程落库
                    threading.Thread(
                        target=lambda: store.log_usage(**_log), daemon=True
                    ).start()
                else:
                    try:
                        await run_in_threadpool(store.log_usage, **_log)
                    except Exception:
                        pass

        return StreamingResponse(gen(), media_type="text/event-stream")

    @router.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        return await _chat_core(request)

    # ── Anthropic Messages 协议（Claude Code / ZCode 等客户端）────
    @router.post("/v1/messages")
    async def anthropic_messages(request: Request):
        """Anthropic /v1/messages 端点：入口翻译成内部 OpenAI 形状后
        复用 /v1/chat/completions 的完整链路（鉴权/额度/选号/重试/用量），
        响应与非流式/流式输出再翻译回 Anthropic 格式。"""
        from .anthropic_adapter import (
            AnthropicStreamTranslator,
            anthropic_error,
            anthropic_to_openai,
            normalize_error_type,
            openai_to_anthropic,
        )

        def convert_error(resp):
            try:
                data = json.loads(resp.body)
            except Exception:
                data = {}
            oai = data.get("error") or {}
            err_type = str(oai.get("type") or "api_error")
            if resp.status_code == 401:
                err_type = "authentication_error"
            elif resp.status_code == 429:
                err_type = "rate_limit_error"
            elif resp.status_code == 403:
                err_type = "permission_error"
            elif err_type == "upstream_error":
                err_type = "api_error"
            status, content = anthropic_error(
                resp.status_code, normalize_error_type(err_type),
                str(oai.get("message") or "上游错误"),
            )
            return JSONResponse(status_code=status, content=content)

        # Authenticate before parsing/bridging, including disabled and invalid keys.
        key_row = await _authenticate(request)
        if isinstance(key_row, JSONResponse):
            return convert_error(key_row)

        # 体积检查必须先于读 body（与 /v1/chat/completions 同口径）——
        # 此前 413 只包在 _chat_core 的 external 分支里，Anthropic 路径
        # 恒走 internal 分支，未认证 POST 可无限大 body 全量进内存
        cl = request.headers.get("content-length") or ""
        try:
            if cl and int(cl) > MAX_BODY_BYTES:
                status, content = anthropic_error(
                    413, "request_too_large",
                    f"请求体过大（上限 {MAX_BODY_BYTES // 1048576}MB）",
                )
                return JSONResponse(status_code=status, content=content)
        except ValueError:
            pass

        try:
            abody = await request.json()
        except Exception:
            status, content = anthropic_error(
                400, "invalid_request_error", "请求体不是合法 JSON"
            )
            return JSONResponse(status_code=status, content=content)
        message_error = (_messages_error(abody.get("messages"), anthropic=True)
                         if isinstance(abody, dict) else "请求体格式错误")
        if isinstance(abody, dict) and "messages" not in abody:
            message_error = "缺少 messages 字段"
        if not message_error and abody.get("system") is not None and not _valid_message_content(
            abody["system"], anthropic=True
        ):
            message_error = "system 格式错误"
        if message_error:
            status, content = anthropic_error(
                400, "invalid_request_error", message_error
            )
            return JSONResponse(status_code=status, content=content)

        payload = anthropic_to_openai(abody)
        payload["_wapi_key_id"] = ""  # 占位：chat_completions 会写入真实值
        model = payload.get("model") or DEFAULT_MODEL
        want_stream = bool(payload.get("stream"))
        # Anthropic 的 system 已由 anthropic_to_openai 转成 messages[0]；
        # 只有当转换结果里确实没有任何 system 消息时才补占位——
        # 占位恒插入会把客户端真实 system 挤到第二位，而 Kimi/Qwen 只取
        # 第一条 system，真实指令会整个丢失（审查发现的真 bug）。
        _has_system = any(
            isinstance(m, dict) and m.get("role") == "system"
            for m in (payload.get("messages") or [])
        )
        if not _has_system and not payload.get("system"):
            # 缺失时 chat 链路没有 system 消息，三家网页端会以「无视工具
            # 说明」的口吻作答（实测：工具型对话回填结果后不认账）。
            # 补一句占位 system，工具注入落在这里。
            payload["system"] = "你是 webai2api 网关转发的助手。"
            payload["messages"].insert(
                0, {"role": "system", "content": payload["system"]}
            )

        # 复用 chat 链路的全部实现（鉴权/额度/选号/重试/用量）：payload 直接
        # 以内存交接，不经过 request body（见 _chat_core 的说明）。
        resp = await _chat_core(request, payload, authenticated_key=key_row)

        # 错误（鉴权/额度/选号/上游）统一转 Anthropic 错误格式
        if resp.status_code != 200:
            return convert_error(resp)

        if not want_stream:
            data = json.loads(resp.body)
            return JSONResponse(openai_to_anthropic(data, model))

        # 流式：把 OpenAI SSE 块流翻译成 Anthropic 事件流
        async def agen():
            tr = AnthropicStreamTranslator(model)
            try:
                async for line in _iter_sse_lines(resp):
                    body_txt = line[5:].strip()
                    if not body_txt or body_txt == "[DONE]":
                        continue
                    try:
                        obj = json.loads(body_txt)
                    except Exception:
                        continue
                    for ev in tr.feed(obj):
                        yield ev
                for ev in tr.finish():
                    yield ev
            except (asyncio.CancelledError, GeneratorExit):
                raise
            except Exception:
                tr.terminal.stream_aborted()
                raise
            finally:
                # 外层被客户端断开（GeneratorExit）时显式关闭内层生成器：
                # 否则内层 gen 悬在 yield 点等 GC，用量记账延迟且断开可能
                # 不被发现（2026-11-02 审查）
                inner_close = getattr(resp.body_iterator, "aclose", None)
                if callable(inner_close):
                    try:
                        await inner_close()
                    except Exception:  # noqa: BLE001
                        pass

        return StreamingResponse(agen(), media_type="text/event-stream")

    return router


async def _stream_with_retry(
    registry, store, payload, model, ac, base, want_acc, allowed, logger, conv=""
):
    """流式请求：先取到第一块「有内容」的数据，失败则换账号重试。

    注意：客户端生成器一开始只发一个空的 role chunk，所以不能拿第一块就判定成功，
    必须等到真正有 content / reasoning / tool_calls 的块，才能确认上游正常。
    """
    tried: set[str] = set()
    last_exc: Exception | None = None
    for attempt in range(MAX_ACCOUNT_TRIES):
        it = None
        try:
            it = ac.client.stream_chat_completion(payload)
            prefix = await run_in_threadpool(_take_until_content, it)
            if prefix is None:
                raise RuntimeError("上游未返回任何内容")
            ac.mark_ok()
            registry.note_auth_ok(ac.account["id"])
            _sticky_set(conv, ac.account["id"])
            return _ChainPrefix(prefix, it), ac, base, last_exc
        except Exception as exc:  # noqa: BLE001
            # 换号重试前显式关掉废弃的生成器：带内错误抛出时它还悬在
            # yield 点，等 GC 收尾才释放上游连接（2026-11-02 审查）
            if it is not None:
                close = getattr(it, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:  # noqa: BLE001
                        pass
            last_exc = exc
            logger.warning(
                "流式请求失败(账号 %s, 第%d次): %s",
                ac.account["name"],
                attempt + 1,
                exc,
            )
            kind = _apply_failure(registry, ac, exc)
            # internal（代码级 bug）立即失败：换号照样复现，把真实异常透给
            # 客户端；auth 不能 break（2026-10-29 冒烟实测抓到）：多账号池
            # 各号凭证独立，死号要排除换下一个；连续两次鉴权失败自动停用。
            if want_acc or kind in ("content", "internal"):
                break
            tried.add(ac.account["id"])
            nxt = registry.pick(model, exclude=tried, allowed=allowed)
            if nxt is None:
                if attempt + 1 >= MAX_ACCOUNT_TRIES:
                    break
                if kind not in ("network", "server", "unknown"):
                    break
                await asyncio.sleep(min(2**attempt, 8))
                continue
            ac = nxt
            base.update(
                account_id=ac.account["id"],
                account_name=ac.account["name"],
                provider=ac.account["provider"],
            )
    if last_exc:
        logger.warning("流式请求最终失败: %s", last_exc)
    # 最后一次异常一并返回：全失败路径的 usage_log/错误提示要用真实原因
    # （此前引用外层未绑定的 last_exc 直接 NameError——2026-11-01 审计）
    return None, ac, base, last_exc


async def _iter_sse_lines(resp):
    """把上游流片段逐条泵成完整 SSE 事件行（不丢块、不留残片）。"""
    buf = ""
    async for chunk in resp.body_iterator:
        buf += chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            if line.startswith("data:"):
                yield line
    tail = buf.strip()
    if tail.startswith("data:"):
        yield tail


def _chunk_has_payload(line: str) -> bool:
    """判断一个 SSE 片段是否包含真实内容（而不是空 role / 心跳）。

    上游一个片段里可能挤了多条 data 事件，逐个解析，避免只看第一条就
    误判「这一块没内容」。
    """
    for ev in _split_sse_events(line):
        if _event_has_payload(ev):
            return True
    return False


def _event_has_payload(line: str) -> bool:
    if not isinstance(line, str) or not line.startswith("data:"):
        return False
    body = line[5:].strip()
    if not body or body == "[DONE]":
        return False
    try:
        obj = json.loads(body)
    except Exception:
        return False
    if obj.get("error"):
        return True
    for ch in obj.get("choices") or []:
        delta = ch.get("delta") or {}
        if (
            delta.get("content")
            or delta.get("reasoning_content")
            or delta.get("tool_calls")
        ):
            return True
        if ch.get("finish_reason"):
            return True
    return False


def _error_of_event(line: str) -> str | None:
    """提取 SSE 片段里适配器下发的带内上游错误（adapters 把上游异常转成
    data: {"error": ...} 块而非抛出，见各 client 的异常包装）。"""
    if not isinstance(line, str) or not line.startswith("data:"):
        return None
    body = line[5:].strip()
    if not body or body == "[DONE]":
        return None
    try:
        obj = json.loads(body)
    except Exception:
        return None
    err = obj.get("error")
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    if isinstance(err, str) and err:
        return err
    return None


def _take_until_content(it, limit: int = 200):
    """消费生成器直到出现有内容的块，返回已消费的块列表。

    带内错误块（上游凭证失效/风控/限流等）直接抛出——2026-10-30 审计发现
    错误块此前被 _event_has_payload 当「有内容」，导致流式换号链被整体绕过、
    失败账号 mark_ok 并粘住会话。抛出后走 _apply_failure 正常分类。

    预算语义（2026-11-02 复审定稿）：两个计数器**任一打满都返回 prefix
    继续**（与旧 for 版打满后的行为一致——前缀非空即视为成功，客户端
    照常收流），而不是判「无内容」换号：
    - limit：非注释、无内容的块数上限（空 role/心跳之外的异常前奏）
    - _KEEPALIVE_BUDGET：SSE 注释行（``: keepalive``）的独立帧数上限。
      心跳不计入 limit（deepseek 429 重试每轮最多 ~60 帧，累积会挤占
      正常预算），但必须有独立上限，否则心跳-only 的挂死流会在这个
      线程池调用里无限循环、prefix 无界增长。
    """
    prefix: list[str | bytes] = []
    events = _SSEEventBuffer()
    seen = 0
    keepalives = 0
    while seen < limit and keepalives < _KEEPALIVE_BUDGET:
        try:
            line = next(it)
        except StopIteration:
            for event in events.feed("", final=True):
                err = _error_of_event(event)
                if err:
                    raise RuntimeError(f"上游流内错误: {err}")
            return prefix or None
        complete = events.feed(line)
        for event in complete:
            err = _error_of_event(event)
            if err:
                raise RuntimeError(f"上游流内错误: {err}")
        prefix.append(line)
        if any(_event_has_payload(event) for event in complete):
            return prefix
        if line.startswith(b":" if isinstance(line, bytes) else ":"):
            keepalives += 1
        else:
            seen += 1
    return prefix or None


class _ChainPrefix:
    """把「已消费的前缀块」和剩余迭代器拼成完整迭代器。"""

    def __init__(self, prefix, rest):
        self._prefix = prefix
        self._rest = rest

    def __iter__(self):
        yield from self._prefix
        yield from self._rest

    def close(self) -> None:
        close = getattr(self._rest, "close", None)
        if callable(close):
            close()
