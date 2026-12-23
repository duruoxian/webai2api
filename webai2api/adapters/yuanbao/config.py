"""Offline Yuanbao scaffold configuration; no upstream IDs or credentials."""
from __future__ import annotations

from dataclasses import dataclass

PROVIDER = "yuanbao"
PLACEHOLDER_MODEL = "yb-placeholder"
MAX_INFLIGHT_PER_ACCOUNT = 1
MAX_ACTIVE_SESSIONS = 1
RESUME = False
ABORT_TOMBSTONE_S = 30.0


@dataclass(frozen=True, slots=True)
class YuanbaoConfig:
    account_id: str = ""
    default_model: str = PLACEHOLDER_MODEL
    # A caller must opt in AND supply a host. Importing/building never enables it.
    enabled: bool = False


def build_config(store, account: dict) -> YuanbaoConfig:
    """Keep credentials out of this channel; serving integration is P5-c work.

    Deliberately do not read settings, create directories, or enable the channel
    based on an account row. The store argument keeps the usual factory shape.
    """
    return YuanbaoConfig(account_id=str(account.get("id") or ""))


@dataclass(slots=True)
class YuanbaoWebConfig:
    """Serving config for the browser-backed Yuanbao channel.

    No cookie/token columns are copied: the relay uses the account's persistent
    WebView2 profile; the relay_state token is read on demand by the client.
    """

    account_id: str = ""
    default_model: str = "hy4-flash"
    request_timeout: int = 240
    relay_start_timeout: float = 45.0
    daily_request_limit: int = 0
    legacy_reasoning_in_content: bool = False
    search_enabled: bool = False


class ModeSelectionError(ValueError):
    def __init__(self, message: str, *, code: str = "model_unmapped") -> None:
        super().__init__(message)
        self.code = code


def select_model_mode(spec, effort=None) -> tuple[str, tuple[str, ...]]:
    """Select explicit catalog profiles only; never infer wire IDs from labels.

    mode_type is configuration/UI metadata, not an established chat wire field.
    A profile must state its own support_functions, even when that list is empty.
    Legacy specs without modes still work, but cannot claim a reasoning variant.
    """
    modes = getattr(spec, "modes", {})
    mode_type = getattr(spec, "mode_type", None)
    chat_id = getattr(spec, "chat_model_id", "")
    functions = getattr(spec, "support_functions", ())

    def unsupported():
        raise ModeSelectionError(
            "元宝模型不支持该 reasoning_effort 档位",
            code="unsupported_reasoning_effort",
        )

    if not isinstance(modes, dict):
        raise ModeSelectionError("元宝模型档位配置缺失或无效")
    if modes:
        if effort is None:
            effort = "low"
        if not isinstance(effort, str) or effort not in ("low", "high"):
            unsupported()
        profile = modes.get(effort)
        if not isinstance(profile, dict):
            raise ModeSelectionError("元宝请求档位尚无完整内部映射")
        chat_id = profile.get("chat_model_id")
        functions = profile.get("support_functions")
        selected_type = profile.get("mode_type")
        expected_type = 1 if effort == "low" else 2
        if type(selected_type) is not int or selected_type != expected_type:
            raise ModeSelectionError("元宝请求档位类型缺失或无效")
    elif type(mode_type) is int and mode_type == 3:
        if effort is not None and effort != "high":
            unsupported()
    elif effort is not None:
        # An old two-field mapping provides no evidence of mode selection.
        unsupported()
    if not (
        isinstance(chat_id, str) and chat_id.strip()
        and isinstance(functions, (list, tuple))
        and all(isinstance(item, str) and item.strip() for item in functions)
    ):
        raise ModeSelectionError("元宝模型内部字段缺失或无效")
    return chat_id.strip(), tuple(functions)


def build_web_config(store, account: dict) -> YuanbaoWebConfig:
    from ... import models_config

    try:
        default_model = models_config.default_model("yuanbao") or "hy4-flash"
    except Exception:  # noqa: BLE001
        default_model = "hy4-flash"
    return YuanbaoWebConfig(
        account_id=str(account.get("id") or ""),
        default_model=default_model,
        daily_request_limit=0,
    )
