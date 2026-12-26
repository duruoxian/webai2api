"""Ordered upstream failures: wire status, retry policy and account action agree.

Keep non-200 response bodies unchanged; the reason travels in X-Webai-Reason.
Templates are deliberately static: upstream exception text is diagnostic data,
not a public error message (it can contain credentials or request contents).
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

request_id_context: ContextVar[str] = ContextVar("webai_request_id", default="")


class UpstreamChallenge(RuntimeError):
    """An adapter positively identified an interactive verification challenge."""


def is_code_error(exc: Exception | None) -> bool:
    return isinstance(exc, (
        NameError, UnboundLocalError, AttributeError, TypeError, KeyError,
        IndexError, RecursionError, ZeroDivisionError, NotImplementedError,
    ))


@dataclass(frozen=True, slots=True)
class Failure:
    reason: str
    http_status: int
    code: str
    template: str
    failover: Literal["none", "pool", "pool_or_inplace"]
    cooldown_s: int | None
    auth_action: Literal["none", "failure", "ok"]
    mark_bad: bool
    legacy_kind: str
    words: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()

    def matches(self, exc: Exception | None) -> bool:
        if self.reason == "internal_error":
            return is_code_error(exc)
        if self.reason == "unknown_upstream":
            return True
        if self.reason == "challenge_required" and isinstance(exc, UpstreamChallenge):
            return True
        low = str(exc or "").lower()
        return any(w in low for w in self.words) or any(
            re.search(r"(?<![0-9])" + n + r"(?![0-9])", low)
            for n in self.numbers
        )


# §5.5.3: order is the former _friendly_error order, NOT _classify_error.
# None cooldown delegates to mark_bad's provider/rate-specific policy.
BUSY_FAILURE = Failure(
    "session_busy", 409, "upstream_error", "该账号正在处理另一条对话，请稍后重试",
    "none", 0, "none", False, "busy", ("session_busy", "relay_busy"),
)


FAILURE_ORDER: tuple[Failure, ...] = (
    Failure("internal_error", 500, "upstream_error", "网关内部错误，请凭 request_id 查看日志",
            "none", None, "none", False, "internal"),
    Failure("upstream_auth", 401, "upstream_error", "账号凭证已失效，请到面板重新登录该账号",
            "pool", 600, "failure", True, "auth",
            ("refresh_token", "refresh token", "token 已过期", "重新登录"), ("40102",)),
    Failure("upstream_auth", 401, "upstream_error", "账号未登录或登录已过期，请到面板重新登录",
            "pool", 600, "failure", True, "auth",
            ("unauthorized", "authentication", "authorization failed", "invalid token",
             "token expired", "access token", "登录", "凭证"), ("401", "40003")),
    Failure("challenge_required", 403, "upstream_error", "账号被上游风控拦截，请稍后再试或更换账号",
            "pool", 30, "ok", True, "unknown", ("验证码", "captcha", "人机")),
    Failure("challenge_required", 403, "upstream_error", "账号被上游风控拦截，请稍后再试或更换账号",
            "pool", 30, "ok", True, "unknown", ("forbidden", "risk", "风控", "verify"), ("403",)),
    Failure("rate_limited", 429, "upstream_error", "请求过于频繁，已被上游限流，请稍后重试",
            "pool", None, "ok", True, "rate", ("rate limit", "too many", "限流", "频繁"), ("429",)),
    Failure("upstream_timeout", 504, "upstream_error", "上游响应超时，请重试或换用其他模型",
            "pool_or_inplace", 30, "ok", True, "network", ("timeout", "timed out", "超时")),
    Failure("upstream_network", 503, "upstream_error", "无法连接上游服务，请检查网络后重试",
            "pool_or_inplace", 30, "ok", True, "network",
            ("connection", "connect", "network", "网络", "unreachable", "ssl", "握手")),
    Failure("quota_exhausted", 402, "upstream_error", "账号额度不足",
            "pool", 30, "ok", True, "unknown", ("余额", "quota", "insufficient", "额度")),
    Failure("content_filtered", 400, "upstream_error", "内容被上游审核拦截，请调整提问后重试",
            "none", 0, "none", False, "content", ("content", "sensitive", "审核", "违规")),
    Failure("account_banned", 502, "upstream_error", "上游服务异常，请稍后重试或更换账号",
            "pool", None, "none", True, "banned",
            ("封号", "封禁", "被封", "封停", "账号已被限制", "账号异常", "banned", "suspended")),
    Failure("upstream_server", 502, "upstream_error", "上游服务异常，请稍后重试",
            "pool_or_inplace", 30, "ok", True, "server", numbers=("5[0-9][0-9]",)),
    Failure("unknown_upstream", 502, "upstream_error", "上游服务异常，请稍后重试",
            "pool", 30, "ok", True, "unknown"),
)

# 预算耗尽不是上游/账号故障：沿用 429 状态码，但对外 reason 单独标注，
# 避免与限流(rate_limited)或未知上游(unknown_upstream)混淆。不进入 FAILURE_ORDER，
# 因此错误矩阵的 13 行表格与文档三元组保持不变。
ATTEMPT_BUDGET_FAILURE = Failure(
    "attempt_budget_exhausted", 429, "upstream_error", "请求重试次数已达上限，请稍后重试",
    "none", None, "none", False, "budget",
)

TOOL_RESPONSE_FAILURE = Failure(
    "tool_required_error", 422, "upstream_error",
    "模型没有返回有效的工具调用。请先核对已完成的操作，再决定是否继续。",
    "none", None, "none", False, "tool",
)


def classify_failure(exc: Exception | None) -> Failure:
    if getattr(exc, "code", None) == "tool_required_error":
        return TOOL_RESPONSE_FAILURE
    low = str(exc or "").lower()
    if "session_busy" in low or "relay_busy" in low:
        return BUSY_FAILURE
    if "attempt budget exhausted" in low:
        return ATTEMPT_BUDGET_FAILURE
    return next(row for row in FAILURE_ORDER if row.matches(exc))


def allow_inplace(failure: Failure, *, stream: bool) -> bool:
    return failure.failover == "pool_or_inplace" or (
        stream and failure.reason == "unknown_upstream"
    )


def single_send_failure(event: dict) -> Failure:
    """插件只传递本地故障分类，避免把流中原始错误或响应体交给宿主。"""
    status = str(event.get("status") or "")
    if status in {"401", "403", "429"}:
        return classify_failure(RuntimeError(status))
    if event.get("reload") is True:
        return classify_failure(RuntimeError("401"))
    # 中继错误有时只有文字，直连还可能将错误放在 error / data 中。
    details = " ".join(
        str(event.get(key) or "")[:500] for key in ("code", "error", "message", "data", "status")
    )
    return classify_failure(RuntimeError(details.replace("_", " ")))
