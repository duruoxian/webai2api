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
import uuid
from codecs import getincrementaldecoder
from collections import OrderedDict
from logging import Logger
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from .errors import (
    allow_inplace, classify_failure, is_code_error as _is_code_error,
    request_id_context,
)
from .adapters.base import (
    ATTEMPT_BUDGET_TOTAL, AttemptBudget as SharedAttemptBudget,
    AttemptBudgetExhausted,
)
from .adapters.kimi.client import EMPTY_REPLY_MESSAGE as _KIMI_EMPTY_REPLY
from . import models_config
from .platform_caps import effective_caps
from .providers import DEFAULT_MODEL, PROVIDER_META, ProviderDisabledError, ProviderRegistry, infer_provider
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

# 插件在 15 秒后放弃目录请求。两个规则源可各等 8 秒，不能因此错过本机已有模型。
_REGISTRY_SYNC_WAIT_S = 4.0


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
    if getattr(exc, "code", None) == "tool_required_error":
        return "tool_required_error"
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
    # Keep invalid/blank entries restrictive. Filtering them all out must not
    # turn a nonempty stored scope into the empty (= unrestricted) scope.
    models = {str(m).strip().lower() for m in (row.get("models") or [])}
    return accounts, models


def _model_scope_identity(model: str, cfg: dict) -> tuple[str, str] | None:
    raw = str(model or "").strip()
    if not raw:
        return None
    resolved = models_config.resolve_model(raw)
    records = cfg.get("models", {})
    record = next((entry for name, entry in records.items()
                   if str(name).lower() == resolved.lower()), None) if isinstance(records, dict) else None
    if isinstance(record, dict) and record.get("provider"):
        # Only actual catalog records establish alias equivalence. Do not use
        # provider prefix inference or synthesized legacy model metadata here.
        return str(record["provider"]), resolved.lower()
    aliases = cfg.get("aliases", {})
    if (resolved.lower() != raw.lower() or isinstance(aliases, dict)
            and any(str(name).lower() == raw.lower() for name in aliases)):
        # Configured alias cycles, malformed targets and removed models deny
        # even an exact raw spelling; they never become passthrough grants.
        return None
    # Preserve explicit exact-name grants for unregistered passthrough models,
    # without allowing prefix siblings or aliases with unknown targets.
    return "literal", raw.lower()


def _model_scope_allows(model: str, allowed_models) -> bool:
    """One scope rule for listing, both request protocols and fallback hops."""
    if not allowed_models:
        return True
    try:
        cfg = models_config.load()
        identity = _model_scope_identity(model, cfg)
        return identity is not None and any(
            _model_scope_identity(granted, cfg) == identity for granted in allowed_models
        )
    except Exception:  # noqa: BLE001
        # A broken registry must not widen a restricted API key.
        return False


def _error(status: int, message: str, code: str = "invalid_request_error", *,
           reason: str = "", headers: dict | None = None):
    response_headers = dict(headers or {})
    if reason:
        response_headers["X-Webai-Reason"] = reason
    request_id = request_id_context.get()
    if request_id:
        response_headers["X-Request-Id"] = request_id
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": code, "code": code}},
        headers=response_headers,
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


def _friendly_error(exc: Exception | None) -> tuple[int, str]:
    """兼容旧调用面；状态码与账号策略都取自同一有序表。"""
    if isinstance(exc, AttemptBudgetExhausted):
        return 429, "请求重试次数已达上限，请稍后重试"
    failure = classify_failure(exc)
    return failure.http_status, failure.template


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


class _EmptyReply(Exception):
    """本地适配器已完成空响应处理，不能再次生成或给账号降级。"""


def _empty_message(provider: str) -> str:
    if provider == "kimi":
        return _KIMI_EMPTY_REPLY
    return "模型未返回正文或有效工具调用。请先核对已完成的操作，避免重复执行。"


def _is_empty_error(error: object) -> bool:
    return isinstance(error, dict) and error.get("reason") == "empty_response"


def _has_reply_output(message: dict) -> bool:
    """推理参与计费，但只有可见回复或有名称的工具调用才算有效输出。"""
    if _msg_text(message.get("content")).strip() or str(message.get("refusal") or "").strip():
        return True

    def named(fn) -> bool:
        return isinstance(fn, dict) and isinstance(fn.get("name"), str) and bool(fn["name"].strip())

    return named(message.get("function_call")) or any(
        isinstance(call, dict) and named(call.get("function"))
        for call in message.get("tool_calls") or []
    )


def _classify_error(exc: Exception | None) -> str:
    """旧字符串兼容壳，供 admin_api/health 与既有调用者继续使用。"""
    return classify_failure(exc).legacy_kind


def _apply_failure(registry: ProviderRegistry, ac, exc: Exception) -> str:
    """按错误类型更新账号状态，返回分类结果。"""
    if isinstance(exc, AttemptBudgetExhausted):
        return "budget"
    failure = classify_failure(exc)
    kind = failure.legacy_kind
    if kind in {"internal", "busy", "tool"}:
        # 代码级 bug 或单活跃冲突都不是账号的健康失败；busy 不能冷却、
        # 惩罚或触发换号，否则 I1 会退化成 502 + 账号冷却。
        logger = getattr(registry, "logger", None)
        if logger is not None and kind == "internal":
            logger.error(
                "网关内部错误（非账号/上游问题，不冷却不换号）: %s: %s",
                type(exc).__name__,
                exc,
            )
        return kind
    # mark_bad 在同一把锁中更新冷却截止时间与原因。不得覆盖并发的较长冷却。
    if failure.auth_action == "failure":
        registry.note_auth_failure(ac.account["id"])
    elif failure.auth_action == "ok":
        registry.note_auth_ok(ac.account["id"])
    if failure.mark_bad:
        if failure.cooldown_s is None:
            # rate 指数冷却 / provider 封禁冷却仍由账号池唯一决定。
            ac.mark_bad(exc=exc)
        else:
            ac.mark_bad(failure.cooldown_s, exc=exc)
    elif kind == "content":
        ac.mark_ok()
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


MAX_ACCOUNT_TRIES = ATTEMPT_BUDGET_TOTAL  # legacy public name
AttemptBudget = SharedAttemptBudget


def _default_model() -> str:
    try:
        registered = models_config.default_model("deepseek")
    except Exception:  # noqa: BLE001
        registered = ""
    return str(registered or DEFAULT_MODEL)


def _platform_caps(model: str):
    try:
        return effective_caps(infer_provider(model))
    except Exception:  # noqa: BLE001
        return effective_caps("deepseek")


def _pick_account(registry, model: str, *, exclude=None, allowed=None,
                  prefer=None):
    """Pick through the registry while preserving old registry shims.

    New registries receive ``single_active``.  The current ProviderRegistry in
    the P4 worktree predates that keyword, so its provider pool is used as the
    compatibility path and still enforces the base pool's lease filter.
    """
    caps = _platform_caps(model)
    kwargs = {
        "exclude": exclude,
        "allowed": allowed,
        "prefer": prefer,
        "single_active": bool(caps.relay_single_active),
    }
    try:
        return registry.pick(model, **kwargs)
    except TypeError as exc:
        if "single_active" not in str(exc):
            raise
        if not caps.relay_single_active:
            return registry.pick(
                model, exclude=exclude, allowed=allowed, prefer=prefer
            )
        pool_for_model = getattr(registry, "pool_for_model", None)
        if not callable(pool_for_model):
            return registry.pick(
                model, exclude=exclude, allowed=allowed, prefer=prefer
            )
        pool = pool_for_model(model)
        return pool.pick(
            exclude=exclude, allowed=allowed, prefer=prefer, single_active=True
        )


def _all_busy(registry, model: str, allowed=None) -> bool:
    caps = _platform_caps(model)
    if not caps.relay_single_active:
        return False
    fn = getattr(registry, "all_busy", None)
    if callable(fn):
        try:
            return bool(fn(allowed))
        except TypeError:
            return bool(fn())
    try:
        pool = registry.pool_for_model(model)
        fn = getattr(pool, "all_busy", None)
        return bool(fn(allowed)) if callable(fn) else False
    except Exception:  # noqa: BLE001
        return False


def _no_account_error(store, registry, model: str, account_ids: set[str]) -> JSONResponse:
    """选号失败后仅诊断当前模型和授权账号，不修改账号状态。"""
    if _all_busy(registry, model, account_ids or None):
        return _error(
            409, "该账号正在处理另一条对话，请稍后重试",
            "upstream_error", reason="session_busy", headers=_model_headers(model),
        )

    # 实际选中的模型池决定平台（包括智谱智能体 ID 等特殊路由）。
    # 旧 registry 只提供跨平台汇总，仍需逐账号核对归属。
    pool_for_model = getattr(registry, "pool_for_model", None)
    try:
        pool = pool_for_model(model) if callable(pool_for_model) else registry
        provider = getattr(pool, "provider", None) or infer_provider(model)
    except ProviderDisabledError as exc:
        pool, provider = None, exc.provider
    display = PROVIDER_META.get(provider, (provider, ""))[0]
    if pool is None or provider in registry.disabled_providers():
        return _error(
            503, f"「{display}」已在供应商处停用，可在面板重新开启",
            "unavailable", reason="provider_disabled",
        )

    def in_scope(account: dict) -> bool:
        return (account.get("provider", provider) == provider
                and (not account_ids or account.get("id") in account_ids))

    try:
        cooldowns = pool.cooldowns()
        clients = pool.available() if cooldowns else ()
    except Exception:  # noqa: BLE001
        return _error(500, "内部错误：账号池异常", "internal_error", reason="pool_error")
    cooling = []
    for client in clients:
        account = client.account
        left = cooldowns.get(account.get("id"), 0)
        if left > 0 and in_scope(account) and int(account.get("enabled", 1) or 0):
            cooling.append((getattr(client, "last_failure_reason", ""), left))

    # 混合冷却时只提示可重试账号的时间，防止把受限或鉴权失败当成限流。
    waiting = [left for reason, left in cooling
               if reason not in {"upstream_auth", "account_banned"}]
    if waiting:
        secs = max(1, int(min(waiting)))
        return _error(
            429, f"账号冷却中，请在 {secs} 秒后重试",
            "rate_limit_error", reason="pool_cooling", headers={"Retry-After": str(secs)},
        )
    if any(reason == "account_banned" for reason, _ in cooling):
        return _error(
            502, f"「{display}」账号已被上游限制，请检查账号状态",
            "upstream_error", reason="account_banned",
        )

    # 连续鉴权失败会将账号移出活动池并写入 expired。手工停用、未配置、
    # 没有绑定到该平台都缺少过期证据，不能让宿主据此清除用户的登录状态。
    if not cooling:
        try:
            owned = [a for a in store.list_accounts(provider) if in_scope(a)]
        except Exception:  # noqa: BLE001
            owned = []
        if not owned or not all(a.get("health") == "expired" for a in owned):
            msg = ("指定账号当前不可用，请检查账号状态和模型所属平台" if account_ids
                   else "没有可用的账号，请先在面板添加并启用账号")
            return _error(503, msg, "unavailable", reason="no_account_available")

    return _error(
        401, f"「{display}」登录已失效，请重新登录该账号",
        "authentication_error", reason="account_unavailable",
    )


def _adapter_manages_budget(ac) -> bool:
    client = getattr(ac, "client", None)
    return bool(getattr(client, "uses_shared_attempt_budget", False))


def _begin_attempt(ac, budget: AttemptBudget, reason: str = "",
                   payload: dict | None = None) -> bool:
    """Let adapters count their own real attempts; legacy clients count here."""
    if _adapter_manages_budget(ac):
        if payload is not None:
            payload["_wapi_attempt_reason"] = reason
        return budget.remaining > 0
    return budget.take(reason)


def _ensure_attempt_progress(ac, budget: AttemptBudget, reason: str = "",
                             before: int = -1) -> None:
    """Bound adapters that failed before reaching their shared attempt hook."""
    if _adapter_manages_budget(ac) and budget.attempts == before:
        budget.take(reason)


def _request_id_from(request: Request) -> str:
    value = getattr(request.state, "request_id", "") or request_id_context.get()
    return str(value or uuid.uuid4().hex)


_ABORT_STATUS_LOG = {
    # AbortResult.status → 设计书 §5.11 的 abort_status 词表
    "stopped": "stopped",
    "already_done": "stopped",  # 幂等成功
    "unsupported": "stop_unsupported",
    "timeout": "stop_timeout",
    "unknown_request": "stop_failed",
    "error": "stop_failed",
}


def _abort_quietly(ac, request_id: str, logger: Logger, *,
                   provider: str = "", stop_before: str = "unknown") -> None:
    started = time.perf_counter()
    status = "unsupported"
    elapsed = 0
    try:
        target = getattr(ac, "abort", None)
        if not callable(target):
            target = getattr(getattr(ac, "client", None), "abort", None)
        if callable(target):
            try:
                result = target(request_id, timeout_s=2.0)
            except TypeError:
                result = target(request_id)
            status = str(getattr(result, "status", None) or (
                result.get("status") if isinstance(result, dict) else "error"
            ) or "error")
            elapsed = int(getattr(result, "elapsed_ms", 0) or (
                result.get("elapsed_ms", 0) if isinstance(result, dict) else 0
            ) or 0)
    except Exception:  # noqa: BLE001
        status = "error"
    finally:
        if not elapsed:
            elapsed = int((time.perf_counter() - started) * 1000)
        account = getattr(ac, "account", {})
        account = account if isinstance(account, dict) else {}
        # 「停止前上游状态 → 停止动作 → 停止后状态」三段可追溯（§5.11）。
        # 只有上游明确接受停止（stopped/already_done）才算 closed。
        stop_after = "closed" if status in ("stopped", "already_done") else "unknown"
        logger.info(
            "event=cancel request_id=%s provider=%s account_id=%s "
            "stop_before=%s action=abort stop_after=%s "
            "abort_status=%s abort_elapsed_ms=%d",
            request_id,
            provider or str(account.get("provider") or ""),
            account.get("id", ""),
            stop_before,
            stop_after,
            _ABORT_STATUS_LOG.get(status, "stop_failed"),
            elapsed,
        )


def _start_abort(ac, request_id: str, logger: Logger, started: threading.Event,
                 *, provider: str = "", stop_before: str = "unknown") -> None:
    if started.is_set():
        return
    started.set()
    threading.Thread(
        target=_abort_quietly, args=(ac, request_id, logger),
        kwargs={"provider": provider, "stop_before": stop_before},
        daemon=True,
    ).start()


class _SSEEventBuffer:
    """Accumulate raw chunks until complete SSE event boundaries are present.

    Bytes chunks are decoded incrementally: a multi-byte UTF-8 character split
    across two upstream chunks must not degrade into U+FFFD, otherwise the
    in-band error observation (`_error_of_event` / `classify_failure`) loses
    classification words such as ``额度``.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._decoder = getincrementaldecoder("utf-8")("replace")

    def eof_separator(self) -> str:
        """避免补发的 DONE 与未换行的最后一帧粘在一起。"""
        if not self._buffer:
            return ""
        return "\n" if self._buffer.endswith("\n") else "\n\n"

    def feed(self, chunk: str | bytes, *, final: bool = False) -> list[str]:
        if isinstance(chunk, bytes):
            text = self._decoder.decode(chunk, final=final)
        else:
            text = str(chunk)
            if final:
                # 流真正结束：把解码器里残留的半字符冲刷成替换字符。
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


class _RequestBodyTooLarge(ValueError):
    """The declared or actually received body exceeds the shared API limit."""


async def _request_json(request: Request):
    """Read once with a real byte limit, including chunked/false-length bodies.

    The early model observer and both protocols share this result. Cache the
    parsed JSON (or rejection), not an unbounded Request.body() copy. Stop on
    the first crossing chunk without draining the rest of the request.
    """
    state = request.state
    if getattr(state, "_wapi_body_too_large", False):
        raise _RequestBodyTooLarge()
    if getattr(state, "_wapi_invalid_json", False):
        raise ValueError("invalid JSON body")
    if hasattr(state, "_wapi_json_body"):
        return state._wapi_json_body
    try:
        declared = int(request.headers.get("content-length") or "0")
    except ValueError:
        declared = 0
    if declared > MAX_BODY_BYTES:
        state._wapi_body_too_large = True
        raise _RequestBodyTooLarge()
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            state._wapi_body_too_large = True
            raise _RequestBodyTooLarge()
        body.extend(chunk)
    try:
        parsed = json.loads(body)
    except Exception:
        state._wapi_invalid_json = True
        raise
    state._wapi_json_body = parsed
    return parsed


async def _set_early_requested_model(request: Request, internal: dict | None = None) -> str:
    """Best-effort model for early errors; body reads obey the same byte limit."""
    model = _default_model()
    try:
        parsed = internal if isinstance(internal, dict) else await _request_json(request)
        candidate = parsed.get("model") if isinstance(parsed, dict) else None
        if isinstance(candidate, str) and candidate.strip():
            model = candidate.strip()
    except Exception:  # noqa: BLE001
        # The authenticated caller gets the cached 400/413 later without
        # re-reading or accepting a model extracted from a partial body.
        pass
    request.state.requested_model = model
    return model


def _hop_targets(requested: str, allowed_models=None) -> list[str]:
    from . import models_config as mc

    source = mc.resolve_model(requested)
    provider = mc.provider_for(source)
    policy = mc.fallback_policy(provider)
    if not policy.get("enabled"):
        return []
    allowed = {str(m).lower() for m in (allowed_models or ())}
    limit = max(0, min(3, int(policy.get("max_hops") or 0)))
    seen = {requested.lower(), source.lower()}
    targets = []
    for raw in mc.fallback_chain(source):
        target = mc.resolve_model(raw)
        low = target.lower()
        if (not target or low in seen or not _model_scope_allows(raw, allowed)
                or mc.is_unknown_model(target) or mc.provider_for(target) != provider
                or mc.quality(target).get("state") == "degraded"):
            continue
        seen.add(low)
        targets.append(target)
    return targets[:limit]


def _safe_model_header(value: object) -> str | None:
    """Optional diagnostic header, not a restriction on JSON model IDs.

    Starlette encodes header values as latin-1. Non-latin-1 or control-bearing
    model names remain valid in requests/responses but must not break HTTP.
    """
    if not isinstance(value, str) or not value or len(value) > 512:
        return None
    if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value):
        return None
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return None
    return value


def _model_headers(requested: str, effective: str = "") -> dict[str, str]:
    requested = str(requested or _default_model())
    effective = effective or requested
    headers = {}
    safe_model = _safe_model_header(effective)
    if safe_model is not None:
        headers["X-WebAI2API-Model"] = safe_model
    if effective != requested:
        safe_fallback = _safe_model_header(f"{requested}->{effective}")
        if safe_fallback is not None:
            headers["X-WebAI2API-Fallback"] = safe_fallback
    return headers


async def _retry_account(registry, ac, model, exc, tried, targets, allowed,
                         want_acc, budget, payload, base, *, stream):
    failure = classify_failure(exc)
    caps = _platform_caps(model)
    if (
        payload.get("_wapi_single_send")
        or want_acc
        or caps.account_bound
        or failure.failover == "none"
        or not budget.remaining
    ):
        return None, model
    tried.add(ac.account["id"])
    nxt = _pick_account(registry, model, exclude=tried, allowed=allowed)
    if nxt is None:
        # Challenge/quota deliberately remain pool-only even though their legacy
        # compatibility string is unknown.  Neither is an inplace/model retry.
        can_hop = failure.legacy_kind in {"rate", "server", "network", "unknown"} and (
            failure.reason not in {"challenge_required", "quota_exhausted"}
        )
        if can_hop:
            for target in targets:
                nxt = _pick_account(registry, target, allowed=allowed)
                if nxt is not None:
                    model = target
                    payload["model"] = target
                    tried.clear()
                    base["model_effective"] = target
                    base["fallback_hops"] += 1
                    break
        if nxt is None:
            if not allow_inplace(failure, stream=stream):
                return None, model
            healthy = getattr(ac, "healthy", None)
            if callable(healthy) and not healthy():
                return None, model
            await asyncio.sleep(min(2 ** (budget.attempts - 1), 8))
            if callable(healthy) and not healthy():
                return None, model
            nxt = ac
    base.update(account_id=nxt.account["id"], account_name=nxt.account["name"],
                provider=nxt.account["provider"])
    return nxt, model


def create_gateway_router(
    store: Store, registry: ProviderRegistry, logger: Logger
) -> APIRouter:
    router = _fresh_router()
    registration_sync: asyncio.Task | None = None

    @router.get("/v1/models")
    async def list_models(request: Request):
        nonlocal registration_sync
        key = _extract_api_key(request)
        row = await run_in_threadpool(store.find_key, key) if key else None
        if not key or not row:
            logger.warning(
                "鉴权失败 path=/v1/models key=%s auth=%s ua=%s",
                _mask_key(key),
                _mask_key(request.headers.get("authorization", "")),
                (request.headers.get("user-agent") or "")[:120],
            )
            return _error(401, "缺少或无效的 API Key", "authentication_error", reason="api_key_invalid")
        if not row.get("enabled"):
            return _error(403, "该 API Key 已被禁用", "permission_error", reason="key_forbidden")
        allowed_accs, allowed_models = _key_scope(row)
        registering = (
            getattr(request.app.state, "headless", False)
            and request.headers.get("x-webai-catalog") == "registry"
        )
        if getattr(request.app.state, "auto_discover_models", False):
            if registering:
                # 同一服务只保留一个在途规则同步。超时后同步继续，各请求仍独立读取本地授权和账号状态。
                if registration_sync is None or registration_sync.done():
                    registration_sync = asyncio.create_task(
                        run_in_threadpool(_maybe_sync_models, store, registry, request, rules_only=True)
                    )
                await asyncio.wait({registration_sync}, timeout=_REGISTRY_SYNC_WAIT_S)
            else:
                await run_in_threadpool(_maybe_sync_models, store, registry, request)
        if registering:
            catalog = await run_in_threadpool(registry.registration_catalog, allowed_accs)
        else:
            catalog = await run_in_threadpool(registry.model_catalog)
        if allowed_models:
            catalog = [
                m
                for m in catalog
                if _model_scope_allows(str(m.get("id", "")), allowed_models)
            ]
        return {"object": "list", "data": catalog}

    async def _authenticate(request: Request):
        key = _extract_api_key(request)
        key_row = await run_in_threadpool(store.find_key, key) if key else None
        model_headers = _model_headers(getattr(request.state, "requested_model", ""))
        if not key_row:
            logger.warning(
                "鉴权失败 path=%s key=%s auth=%s api-key=%s ua=%s",
                request.url.path,
                _mask_key(key),
                _mask_key(request.headers.get("authorization", "")),
                _mask_key(request.headers.get("x-api-key", "") or request.headers.get("api-key", "")),
                (request.headers.get("user-agent") or "")[:120],
            )
            return _error(401, "缺少或无效的 API Key", "authentication_error",
                          reason="api_key_invalid", headers=model_headers)
        if not key_row.get("enabled"):
            return _error(403, "该 API Key 已被禁用", "permission_error",
                          reason="key_forbidden", headers=model_headers)
        return key_row

    async def _chat_core(request: Request, internal: dict | None = None, *,
                         authenticated_key: dict | None = None):
        """chat 链路的实现体。

        `internal` 非空表示来自 /v1/messages 的内部调用：直接复用已在内存
        里的 payload。绝不能改写 `request._body` 再递归调用——Starlette 会
        把 body 缓存住，改写后 request.json() 仍返回旧内容（Anthropic 原始
        body），导致整条链路按错误形状跑。
        """
        request.state.requested_model = _default_model()
        key_row = authenticated_key if authenticated_key is not None else await _authenticate(request)
        if isinstance(key_row, JSONResponse):
            return key_row
        await _set_early_requested_model(request, internal)

        try:
            payload = dict(internal) if internal is not None else await _request_json(request)
        except _RequestBodyTooLarge:
            return _error(413, f"请求体过大（上限 {MAX_BODY_BYTES // 1048576}MB）",
                          "request_too_large", reason="request_too_large")
        except Exception:
            return _error(400, "请求体不是合法 JSON", reason="invalid_request_error")
        if not isinstance(payload, dict):
            return _error(400, "请求体格式错误", reason="invalid_request_error")
        message_error = _messages_error(payload.get("messages"))
        if message_error:
            return _error(400, message_error, reason="invalid_request_error")

        normalize_reasoning(payload)
        model = str(payload.get("model") or "").strip() or _default_model()
        headless = getattr(getattr(request.scope.get("app"), "state", None), "headless", False)
        # 部分宿主按供应商/模型传参。保留已经完整注册的同名模型，
        # 仅解析本插件前缀，随后仍按实际模型检查 Key 授权。
        if headless and model.startswith("webai2api/") and models_config.is_unknown_model(model):
            model = model.removeprefix("webai2api/").strip()
            if not model:
                return _error(400, "缺少模型名", reason="invalid_request_error")
        # 选号、粘性指纹、适配器实际请求与记账必须使用同一个默认值。
        # 尤其 Anthropic 转换后含 model=""，适配器不能再各自回落默认。
        payload["model"] = model
        request.state.requested_model = model
        stream = bool(payload.get("stream"))
        # 内部字段（下划线前缀）：仅本进程使用，translator 白名单取字段不会转发到上游。
        payload["_wapi_key_id"] = key_row["id"]
        request_id = _request_id_from(request)
        payload["_wapi_request_id"] = request_id
        # 策略只由本地运行模式决定，客户端不能在请求体中开启重放。
        payload.pop("_wapi_attempt_reason", None)
        if headless:
            payload["_wapi_single_send"] = True
        else:
            payload.pop("_wapi_single_send", None)
        payload["_wapi_attempt_budget"] = AttemptBudget(1 if headless else MAX_ACCOUNT_TRIES)

        allowed_accs, allowed_models = _key_scope(key_row)
        if not _model_scope_allows(model, allowed_models):
            return _error(403, f"该 API Key 无权使用模型 {model}", "permission_error", reason="key_model_denied")

        started = time.perf_counter()
        want_acc = request.headers.get("x-account-id", "").strip()
        if want_acc and allowed_accs and want_acc not in allowed_accs:
            return _error(403, "该 API Key 无权使用指定账号", "permission_error", reason="key_account_denied")
        conv = _conv_key(payload, key_row["id"])
        payload["_wapi_conv_key"] = conv
        caps = _platform_caps(str(model))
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
            # 插件的固定账号也必须经过目标平台的健康、冷却与额度检查。
            # 单元素范围不会改选其它账号。桌面版保留原显式点名语义。
            if want_acc and not headless:
                ac = registry.pick_by_id(want_acc)
                if ac is not None and callable(getattr(ac, "healthy", None)) and not ac.healthy():
                    ac = None
            else:
                ac = _pick_account(
                    registry, str(model), allowed={want_acc} if want_acc else allowed_accs or None,
                    prefer=sticky or None,
                )
        except ProviderDisabledError:
            ac = None
        except Exception as exc:  # noqa: BLE001
            logger.error("选号失败: %s", exc)
            return _error(500, "内部错误：账号池异常", "internal_error", reason="pool_error")
        if ac is None:
            scope = {want_acc} if want_acc else allowed_accs
            return await run_in_threadpool(_no_account_error, store, registry, model, scope)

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
            model_effective=model,
            fallback_hops=0,
            attempts=0,
            retry_reasons=[],
            request_id=request_id,
        )
        budget = payload["_wapi_attempt_budget"]
        targets = iter(()) if headless or want_acc else iter(_hop_targets(model, allowed_models))
        effective = model

        if not stream:
            resp = None
            last_exc: Exception | None = None
            tried: set[str] = set()
            while _begin_attempt(
                ac, budget, classify_failure(last_exc).reason, payload
            ):
                budget.update_usage(base)
                before = budget.attempts
                try:
                    resp = await run_in_threadpool(ac.client.chat_completion, payload)
                    _ensure_attempt_progress(
                        ac, budget, classify_failure(last_exc).reason, before
                    )
                    budget.update_usage(base)
                    ac.mark_ok()
                    registry.note_auth_ok(ac.account["id"])
                    _sticky_set(conv, ac.account["id"])
                    break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    logger.warning(
                        "非流式请求失败(账号 %s, 第%d次): %s",
                        ac.account["name"],
                        budget.attempts,
                        exc,
                    )
                    _apply_failure(registry, ac, exc)
                    # 适配器在一次 client 调用内部可能真实打开上游多次
                    # （DeepSeek 429 重试 3 次）：失败路径同样回写真实
                    # attempts；未到达上游 hook 就失败的 adapter 计一次，
                    # 保证 while 预算循环不会空转到无穷。
                    _ensure_attempt_progress(
                        ac, budget, classify_failure(exc).reason, before
                    )
                    budget.update_usage(base)
                    nxt, effective = await _retry_account(
                        registry, ac, effective, exc, tried, targets,
                        allowed_accs or None, want_acc, budget, payload, base,
                        stream=False,
                    )
                    if nxt is None:
                        break
                    ac = nxt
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
                return _error(code, msg, "upstream_error",
                              reason=classify_failure(last_exc).reason,
                              headers=_model_headers(model))
            p, c, t = _usage_tokens_from_openai(resp)
            if not p:
                p = _estimate_prompt(payload)
            if not c and "completion_tokens" not in (resp.get("usage") or {}):
                output = _response_text(resp)
                if not headless or output.strip():
                    c = _estimate_completion(payload, output)
            if not t:
                t = p + c
            empty_hit = not any(
                _has_reply_output(ch.get("message") or {}) for ch in resp.get("choices") or []
            )
            try:
                await run_in_threadpool(
                    store.log_usage,
                    prompt_tokens=p,
                    completion_tokens=c,
                    total_tokens=t,
                    **base,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="error:empty_response" if empty_hit else "ok",
                    error_code="empty_response" if empty_hit else "",
                )
            except Exception as exc:  # noqa: BLE001
                # 对话已成功、token 已消耗：记账失败绝不能把 200 变成 500
                #（客户端会重试导致双倍消耗；2026-11-02 审查）
                logger.warning("非流式记账失败（响应正常返回）: %s", exc)
            if not empty_hit:
                try:
                    from . import catalog_sync

                    await run_in_threadpool(catalog_sync.mark_model_smoke_passed, effective)
                except Exception:  # noqa: BLE001
                    pass
            if empty_hit and (headless or base["provider"] == "kimi"):
                return _error(422, _empty_message(base["provider"]), "upstream_error", reason="empty_response",
                              headers=_model_headers(model, effective))
            return JSONResponse(resp, headers=_model_headers(model, effective))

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
            budget=budget,
            targets=targets,
        )
        effective = base["model_effective"]
        ttft_ms = int((time.perf_counter() - t_pick) * 1000)
        if first_chunk is None:
            empty_hit = isinstance(stream_last_exc, _EmptyReply)
            # 对齐非流式路径：全部账号失败也要记 usage_log，否则面板的
            # 流式失败统计整段缺失（2026-10-30 审计 P2-4）。
            # 记账失败不能吞掉友好错误响应（2026-11-02 复审补齐：这是
            # 全文件最后一处未包护栏的记账调用）
            try:
                await run_in_threadpool(
                    store.log_usage,
                    status="error:empty_response" if empty_hit else f"error:{type(stream_last_exc).__name__}"
                    if stream_last_exc
                    else "error:RuntimeError",
                    **base,
                    latency_ms=int((time.perf_counter() - t_pick) * 1000),
                    error_code="empty_response" if empty_hit else _err_code(stream_last_exc)
                    if stream_last_exc
                    else "all_accounts_failed",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("流式全失败路径记账异常: %s", exc)
            if empty_hit:
                return _error(422, _empty_message(base["provider"]), "upstream_error", reason="empty_response",
                              headers=_model_headers(model, effective))
            code, msg = (
                _friendly_error(stream_last_exc)
                if stream_last_exc
                else (502, "所有可用账号均请求失败，请稍后重试")
            )
            return _error(code, msg, "upstream_error",
                          reason=classify_failure(stream_last_exc).reason,
                          headers=_model_headers(model))

        async def gen():
            guard = OpenAITerminalGuard(provider=base["provider"], model=effective)
            sse_events = _SSEEventBuffer()
            prompt_t = completion_t = total_t = 0
            status = "ok"
            out_parts: list[str] = []
            has_output = False
            has_completion_usage = False
            stream_err = ""  # 流内错误块（前缀成功后无法重试）
            normal_eof = False
            aq: "asyncio.Queue" = asyncio.Queue()
            loop = asyncio.get_event_loop()
            _DONE = object()
            cancelled = threading.Event()
            abort_started = threading.Event()
            producer_done = threading.Event()

            def _push(item):
                try:
                    loop.call_soon_threadsafe(aq.put_nowait, item)
                except RuntimeError:
                    pass

            def _producer():
                # 继续消费「已经拿到前缀」的那个流（不要重新发起请求）。
                # 手动线程不继承 contextvars：显式带入 request_id，续流
                # 线程里的适配器/日志与预取阶段看到同一个 id（payload 里
                # 的 _wapi_request_id 是同一值的另一份载体）。
                token = request_id_context.set(request_id)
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
                    producer_done.set()
                    request_id_context.reset(token)

            threading.Thread(target=_producer, daemon=True).start()
            try:
                while True:
                    item = await aq.get()
                    if isinstance(item, tuple):
                        for event in sse_events.feed("", final=True):
                            guard.observe(event + "\n\n", final=False)
                        guard.observe("", final=True)
                        if guard.terminated:
                            status = "error:post_done"
                            logger.warning("terminal.post_done_exception provider=%s model=%s", base["provider"], effective)
                            break
                        if isinstance(item[1], _EmptyReply):
                            status = "error:empty_response"
                            for tail in guard.at_error(
                                _empty_message(base["provider"]), reason="empty_response",
                                request_id=request_id,
                            ):
                                yield tail
                            break
                        status = f"error:{type(item[1]).__name__}"
                        logger.warning("流式请求失败 request_id=%s: %s", request_id, item[1])
                        _apply_failure(registry, ac, item[1])
                        failure = classify_failure(item[1])
                        if failure.reason == "tool_required_error":
                            status = "error:tool_required_error"
                        for tail in guard.at_error(
                            failure.template, reason=failure.reason,
                            request_id=request_id,
                        ):
                            yield tail
                        break
                    normal_eof = item is _DONE
                    line = "" if normal_eof else item
                    if normal_eof:
                        separator = sse_events.eof_separator()
                    if line or normal_eof:
                        # 原始 chunk 交给跨块缓冲：bytes 由增量 UTF-8 解码器
                        # 解码（多字节字符跨 chunk 拆开时不得出现替换字符，
                        # 否则带内错误的分类词会被观察链路丢掉）。
                        #
                        # 拆多事件帧再逐条解析（与 _chunk_has_payload 同口径：
                        # 上游可能把多个 data 一次性刷进同一 chunk，整帧只
                        # 解析一次会漏掉后续事件的 usage/finish/内容）。
                        # guard 接收原始 chunk，只有完整 SSE 事件才推进终止状态；
                        # 跨 chunk 的 data: [DO + NE] 必须在第二块拼成后才观察。
                        # 解析统计使用同一跨 chunk buffer，不能把半帧当坏 JSON。
                        events = sse_events.feed(line, final=normal_eof)
                        for ev in events:
                            was_done = bool(guard.done_seen)
                            guard.observe(ev + "\n\n", final=False)
                            # 所有事件统一解析再分流。此前用 `"usage" in line`
                            # 子串预分流：正文/错误文案里带 "usage" 字样的块会
                            # 走错分支（2026-10-30 审计遗留，2026-11-02 修复）。
                            obj = _event_object(ev)
                            if not obj:
                                continue
                            # 流内（前缀成功之后）的错误块：不可重试（已在
                            # 下发），但必须记账并给账号冷却，不能当成功
                            if obj.get("error"):
                                guard.mark_in_band_error()
                                if (not was_done and (headless or base["provider"] == "kimi")
                                        and _is_empty_error(obj["error"])):
                                    # 兼容模式将思考包装进 content，不能让它覆盖适配器的显式空响应。
                                    if status == "ok":
                                        status = "error:empty_response"
                                    continue
                                if not was_done:
                                    emsg = _error_of_event(obj) or "上游流内错误"
                                    if not stream_err:
                                        _apply_failure(registry, ac, RuntimeError(emsg))
                                    status = "error:upstream_stream"
                                    stream_err = emsg[:120]
                                logger.warning("流内上游错误块 request_id=%s", request_id)
                            u = obj.get("usage")
                            if isinstance(u, dict) and u:
                                has_completion_usage |= "completion_tokens" in u
                                prompt_t = int(u.get("prompt_tokens") or prompt_t)
                                completion_t = int(
                                    u.get("completion_tokens") or completion_t
                                )
                                total_t = int(u.get("total_tokens") or total_t)
                            # usage 与 choices 可以在同一帧。计费文本和可见结果分别判断。
                            if was_done:
                                continue
                            for ch in obj.get("choices") or []:
                                d = ch.get("delta") or {}
                                has_output = has_output or _has_reply_output(d)
                                for piece in (d.get("content"), d.get("reasoning_content")):
                                    if piece and len(out_parts) < 200000:
                                        out_parts.append(str(piece))
                    if normal_eof:
                        for tail in guard.at_eof():
                            yield separator + tail
                        break
                    yield line
            except (asyncio.CancelledError, GeneratorExit):
                # 客户端断开：通知上游线程停止拉取，避免继续消耗额度。
                # 两条断开路径都要接：任务被取消时在 await 点抛 CancelledError；
                # 取消落在 yield 点时生成器由 aclose() 收尾、抛的是
                # GeneratorExit——此前只捕前者，断开没被发现，producer 会把
                # 上游流拉完（白耗额度）且 status 记成 ok（2026-11-02 审查）。
                cancelled.set()
                # 停止前上游状态：DONE 已观察/生产者已收尾 = closed，否则仍在
                # streaming（设计书 §5.11 要求「停止前 → 动作 → 停止后」可追溯）。
                stop_before = (
                    "closed"
                    if (normal_eof or guard.terminated or producer_done.is_set())
                    else "streaming"
                )
                _start_abort(
                    ac, request_id, logger, abort_started,
                    provider=str(base.get("provider") or ""),
                    stop_before=stop_before,
                )
                status = "cancelled"
                raise
            finally:
                if status != "cancelled" and not abort_started.is_set():
                    # 正常/异常收尾不触发 abort；重复取消也由 Event 保证幂等。
                    pass
                # 上游没给 usage 时用估算兜底，保证面板/客户端都有数
                if not prompt_t:
                    prompt_t = _estimate_prompt(payload)
                if not completion_t and not has_completion_usage:
                    output = "".join(out_parts)
                    if not headless or output.strip():
                        completion_t = _estimate_completion(payload, output)
                if not total_t:
                    total_t = prompt_t + completion_t
                if status == "error:upstream_stream":
                    err = stream_err[:120] or "upstream_stream"
                elif status == "error:tool_required_error":
                    err = "tool_required_error"
                elif status == "error:empty_response" or (status == "ok" and not has_output):
                    status = "error:empty_response"
                    err = "empty_response"
                elif status == "ok":
                    err = ""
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
                    if status == "ok" and err == "":
                        try:
                            from . import catalog_sync

                            await run_in_threadpool(catalog_sync.mark_model_smoke_passed, effective)
                        except Exception:  # noqa: BLE001
                            pass

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers=_model_headers(model, effective))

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
            return JSONResponse(status_code=status, content=content,
                                headers={k: v for k, v in resp.headers.items()
                                         if k.lower().startswith("x-") or k.lower() == "retry-after"})

        # 同 OpenAI：无效/缺失 Key 优先 401 且完全不读 body；只有通过
        # 鉴权才安全提取模型与解析 JSON，超限回 413，不重复读取 body。
        request.state.requested_model = _default_model()
        key_row = await _authenticate(request)
        if isinstance(key_row, JSONResponse):
            return convert_error(key_row)
        await _set_early_requested_model(request)
        try:
            abody = await _request_json(request)
        except _RequestBodyTooLarge:
            status, content = anthropic_error(
                413, "request_too_large",
                f"请求体过大（上限 {MAX_BODY_BYTES // 1048576}MB）",
            )
            return JSONResponse(status_code=status, content=content,
                                headers={"X-Webai-Reason": "request_too_large"})
        except Exception:
            status, content = anthropic_error(
                400, "invalid_request_error", "请求体不是合法 JSON"
            )
            return JSONResponse(status_code=status, content=content,
                                headers={"X-Webai-Reason": "invalid_request_error"})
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
            return JSONResponse(status_code=status, content=content,
                                headers={"X-Webai-Reason": "invalid_request_error"})

        payload = anthropic_to_openai(abody)
        payload["_wapi_key_id"] = ""  # 占位：chat_completions 会写入真实值
        model = str(payload.get("model") or "").strip() or _default_model()
        payload["model"] = model
        request.state.requested_model = model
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

        response_headers = {k: v for k, v in resp.headers.items()
                            if k.lower().startswith("x-")}
        effective = resp.headers.get("X-WebAI2API-Model", model)
        if not want_stream:
            data = json.loads(resp.body)
            return JSONResponse(openai_to_anthropic(data, effective), headers=response_headers)

        # 流式：把 OpenAI SSE 块流翻译成 Anthropic 事件流
        async def agen():
            tr = AnthropicStreamTranslator(effective, provider=infer_provider(effective))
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
                # S7: observation only; no synthetic frames after inner abort.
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

        return StreamingResponse(agen(), media_type="text/event-stream",
                                 headers=response_headers)

    return router


async def _stream_with_retry(
    registry, store, payload, model, ac, base, want_acc, allowed, logger, conv="",
    *, budget=None, targets=None,
):
    """流式请求：先取到第一块「有内容」的数据，失败则换账号重试。

    注意：客户端生成器一开始只发一个空的 role chunk，所以不能拿第一块就判定成功，
    必须等到真正有 content / reasoning / tool_calls 的块，才能确认上游正常。
    """
    budget = budget if budget is not None else AttemptBudget()
    targets = targets if targets is not None else iter(())
    base.setdefault("model_effective", model)
    base.setdefault("fallback_hops", 0)
    tried: set[str] = set()
    last_exc: Exception | None = None
    while _begin_attempt(ac, budget, classify_failure(last_exc).reason, payload):
        budget.update_usage(base)
        it = None
        before = budget.attempts
        try:
            it = ac.client.stream_chat_completion(payload)
            strict = bool(payload.get("_wapi_single_send"))
            if strict:
                it = _require_stream_output(it)
            prefix = await run_in_threadpool(_take_until_content, it, strict=strict,
                                             provider=base.get("provider", ""))
            if prefix is None:
                raise RuntimeError("上游未返回任何内容")
            _ensure_attempt_progress(
                ac, budget, classify_failure(last_exc).reason, before
            )
            budget.update_usage(base)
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
            if isinstance(exc, _EmptyReply):
                # 空响应已由适配器处理，保留实际尝试次数，不再重放工具或轮换账号。
                _ensure_attempt_progress(ac, budget, classify_failure(last_exc).reason, before)
                budget.update_usage(base)
                return None, ac, base, exc
            last_exc = exc
            logger.warning(
                "流式请求失败(账号 %s, 第%d次): %s",
                ac.account["name"],
                budget.attempts,
                exc,
            )
            _apply_failure(registry, ac, exc)
            # 同非流式：适配器内部真实打开的上游次数必须落回 usage，
            # 未消耗预算的失败也计入，保证总打开次数 ≤ 5。
            _ensure_attempt_progress(
                ac, budget, classify_failure(exc).reason, before
            )
            budget.update_usage(base)
            nxt, model = await _retry_account(
                registry, ac, model, exc, tried, targets, allowed, want_acc,
                budget, payload, base, stream=True,
            )
            if nxt is None:
                break
            ac = nxt
    if last_exc:
        logger.warning("流式请求最终失败: %s", last_exc)
    # 最后一次异常一并返回：全失败路径的 usage_log/错误提示要用真实原因
    # （此前引用外层未绑定的 last_exc 直接 NameError——2026-11-01 审计）
    return None, ac, base, last_exc


async def _iter_sse_lines(resp):
    """把上游流片段逐条泵成完整 SSE 事件行（不丢块、不留残片）。"""
    events = _SSEEventBuffer()
    async for chunk in resp.body_iterator:
        for line in events.feed(chunk):
            yield line
    for line in events.feed("", final=True):
        yield line


def _chunk_has_payload(line: str) -> bool:
    """判断一个 SSE 片段是否包含真实内容（而不是空 role / 心跳）。

    上游一个片段里可能挤了多条 data 事件，逐个解析，避免只看第一条就
    误判「这一块没内容」。
    """
    for ev in _split_sse_events(line):
        if _event_has_payload(ev):
            return True
    return False


def _event_object(line: str) -> dict:
    if not isinstance(line, str) or not line.startswith("data:"):
        return {}
    body = line[5:].strip()
    if not body or body == "[DONE]":
        return {}
    try:
        obj = json.loads(body)
    except Exception:
        return {}
    return obj if isinstance(obj, dict) else {}


def _event_has_payload(line: str | dict) -> bool:
    obj = line if isinstance(line, dict) else _event_object(line)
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


def _error_of_event(line: str | dict) -> str | None:
    """提取 SSE 片段里适配器下发的带内上游错误（adapters 把上游异常转成
    data: {"error": ...} 块而非抛出，见各 client 的异常包装）。"""
    obj = line if isinstance(line, dict) else _event_object(line)
    err = obj.get("error")
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    if isinstance(err, str) and err:
        return err
    return None


def _require_stream_output(it):
    """插件端先保留思考与心跳，收到正文后立即恢复原流直通。

    仅在首个有效输出前按帧观察。不能先转发空的 finish 或 [DONE]，
    否则客户端会先结束本轮，无法再显示 empty_response。
    """
    boundary = re.compile(rb"\r?\n\r?\n")
    pending = bytearray()
    try:
        for part in it:
            pending.extend(part if isinstance(part, bytes) else part.encode("utf-8"))
            while match := boundary.search(pending):
                raw = bytes(pending[:match.end()])
                del pending[:match.end()]
                for event in _split_sse_events(raw):
                    obj = _event_object(event)
                    choices = obj.get("choices") or []
                    if obj.get("error") or any(_has_reply_output(c.get("delta") or {}) for c in choices):
                        # 后续数据无需改写，包括与正文在同一块里的其他事件。
                        yield raw + bytes(pending)
                        yield from it
                        return
                    if event[5:].strip() == "[DONE]" or any(c.get("finish_reason") for c in choices):
                        raise _EmptyReply()
                yield raw
        if pending:
            # 兼容最后一个 data 事件未写双换行的本地适配器。
            for event in _split_sse_events(bytes(pending)):
                obj = _event_object(event)
                if obj.get("error") or any(_has_reply_output(c.get("delta") or {})
                                           for c in obj.get("choices") or []):
                    yield bytes(pending)
                    return
        raise _EmptyReply()
    finally:
        close = getattr(it, "close", None)
        if callable(close):
            close()


def _take_until_content(it, limit: int = 200, *, strict: bool = False, provider: str = ""):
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
        line = next(it, None)
        complete = events.feed(line if line is not None else "", final=line is None)
        has_payload = False
        for event in complete:
            obj = _event_object(event)
            if (strict or provider == "kimi") and _is_empty_error(obj.get("error")):
                raise _EmptyReply()
            err = _error_of_event(obj)
            if err:
                raise RuntimeError(f"上游流内错误: {err}")
            if strict:
                if any(
                    _has_reply_output(d) or d.get("reasoning_content")
                    for ch in obj.get("choices") or [] if (d := ch.get("delta") or {})
                ):
                    # 一个块可能依次包含正文、终止和错误。交回原始块给 gen 按序处理。
                    has_payload = True
                    break
            else:
                has_payload = has_payload or _event_has_payload(obj)
        if line is None:
            return prefix or None
        prefix.append(line)
        if has_payload:
            return prefix
        if line.startswith(b":" if isinstance(line, bytes) else ":"):
            keepalives += 1
        else:
            seen += 1
    if keepalives >= _KEEPALIVE_BUDGET:
        count_terminal("keepalive_only")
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


def _maybe_sync_models(
    store: Store, registry: ProviderRegistry, request: Request | None = None, *, rules_only: bool = False
) -> None:
    """Best-effort TTL-cached model sync; ``?refresh=1`` forces immediate refresh."""
    try:
        from . import catalog_sync

        force = bool(
            request is not None
            and request.query_params.get("refresh", "").strip().lower() in ("1", "true", "yes")
        )
        use_default_remote = bool(
            request is not None and getattr(request.app.state, "remote_rules_default", False)
        )
        if rules_only:
            # Magpie 注册只同步纯数据规则，避免模型刷新探测任何 AI 账号。
            from . import remote_catalog

            if not models_config.load().get("catalog_empty"):
                remote_catalog.sync_if_enabled(store, force=force, use_default=use_default_remote)
            return
        catalog_sync.sync(
            store,
            registry,
            force=force,
            use_default_remote_rules=use_default_remote,
        )
    except Exception:  # noqa: BLE001
        pass
