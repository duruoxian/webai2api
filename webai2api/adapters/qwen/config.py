"""通义千问网页版适配器配置。

协议要点（2026-10 实测确认）：
- OpenWebUI 架构：POST https://chat.qwen.ai/api/v2/chat/completions?chat_id=<id>
- 鉴权 Authorization: Bearer <access_token>（localStorage / 状态树里的 token 字段）
- 响应外层信封：HTTP 200 + {"success": true/false, "data": {...}}
- 模型：qwen3.7-plus / qwen3.8-max / qwen3.8-omni-flash（capabilities.thinking=true）
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field

from ... import models_config

DEFAULT_BASE_URL = "https://chat.qwen.ai"
LEGACY_DEFAULT_MODEL = "qwen3.8-max"
log = logging.getLogger("webai2api.adapters.qwen.config")


def _registry_default_model() -> str:
    try:
        resolved = models_config.default_model("qwen")
    except Exception as exc:  # noqa: BLE001
        log.warning("读取 Qwen 注册表默认模型失败，回落到旧默认值: %s", exc)
        return LEGACY_DEFAULT_MODEL
    if resolved:
        return resolved
    log.warning(
        "模型注册表没有可用的 Qwen 默认模型（缺失或全部 degraded），回落到旧默认值 %s",
        LEGACY_DEFAULT_MODEL,
    )
    return LEGACY_DEFAULT_MODEL


@dataclass(slots=True)
class QwenConfig:
    base_url: str = DEFAULT_BASE_URL
    auth_token: str = ""
    cookie: str = ""
    default_model: str = field(default_factory=_registry_default_model)
    default_effort: str = ""
    request_timeout: int = 180
    delete_conversation: bool = False
    session_cache_enabled: bool = True
    session_cache_ttl: int = 43200
    session_cache_max_size: int = 2000
    anti_rate_limit_enabled: bool = True
    anti_rate_limit_min_delay: float = 1.5
    anti_rate_limit_max_delay: float = 3.0
    search_enabled: bool = False
    # LEGACY_REASONING_IN_CONTENT：true 时思考以 <think> 块并入 content
    # （给不认识 reasoning_content 的旧客户端）；空正文兜底不受此开关影响
    legacy_reasoning_in_content: bool = False

    # ── 防风控：设备指纹与节奏 ──
    device_id: str = ""
    user_agent: str = ""
    device_model: str = ""
    long_pause_chance: float = 0.02
    min_request_interval: float = 2.5
    daily_request_limit: int = 600
    max_turns_per_session: int = 80
    # 单会话累计 token 达此值即轮换（0=不限）
    max_tokens_per_session: int = 200000
    session_store_path: str = ""
    proxy: str = ""
    egress: str = "system"
    account_id: str = ""
    relay_enabled: bool = True

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/api/v2/chat/completions"

    @property
    def refresh_url(self) -> str:
        """用登录 cookie 换新 access_token（GET /api/v2/auths/refresh）。"""
        return f"{self.base_url}/api/v2/auths/refresh"

    def chat_delete_url(self, chat_id: str) -> str:
        return f"{self.base_url}/api/v2/chats/{chat_id}"

def _parse_profile(account: dict) -> dict:
    raw = account.get("profile")
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _stable_device_id(account: dict) -> str:
    """账号级固定设备指纹：优先 profile.device_id，否则由账号 id 派生。"""
    prof = _parse_profile(account)
    did = str(prof.get("device_id") or "").strip()
    if did:
        return did
    seed = str(account.get("id") or account.get("name") or "")
    return hashlib.sha256(f"qwen-device:{seed}".encode()).hexdigest()[:32]


def _session_store_path(account: dict) -> str:
    """会话缓存落盘路径：data/qwen_sessions/<账号>.json。失败返回空串。"""
    try:
        from ...paths import user_data_dir

        d = user_data_dir() / "qwen_sessions"
        d.mkdir(parents=True, exist_ok=True)
        aid = str(account.get("id") or "unknown")
        return str(d / f"{aid}.json")
    except Exception:
        return ""


def build_config(store, account: dict) -> QwenConfig:
    """按账号 + 全局默认构造一份 QwenConfig。"""
    def g(key: str, default: str) -> str:
        return store.get_setting(key, default)

    def gb(key: str, default: bool) -> bool:
        return str(g(key, "true" if default else "false")).strip().lower() in (
            "1", "true", "yes", "on")

    prof = _parse_profile(account)
    registry_default = _registry_default_model()
    stored_default = str(g("qwen_default_model", "") or "").strip()
    if stored_default:
        default_model = stored_default
        if stored_default != registry_default:
            log.warning(
                "保留已保存的 Qwen 默认模型 %s；注册表默认值为 %s",
                stored_default, registry_default,
            )
    else:
        default_model = registry_default
    return QwenConfig(
        base_url=g("qwen_base_url", DEFAULT_BASE_URL).rstrip("/"),
        auth_token=account.get("auth_token", ""),
        cookie=account.get("cookie", ""),
        default_model=default_model,
        default_effort=g("qwen_default_effort", ""),
        request_timeout=int(g("qwen_timeout", "180")),
        delete_conversation=not gb("qwen_session_cache", True),
        session_cache_enabled=gb("qwen_session_cache", True),
        session_cache_ttl=int(g("qwen_cache_ttl", "43200")),
        session_cache_max_size=int(g("qwen_cache_max_size", "2000")),
        anti_rate_limit_enabled=gb("qwen_anti_rate_limit", True),
        anti_rate_limit_min_delay=float(g("qwen_anti_min", "1.5")),
        anti_rate_limit_max_delay=float(g("qwen_anti_max", "3.0")),
        search_enabled=gb("qwen_search", False),
        legacy_reasoning_in_content=gb("legacy_reasoning_in_content", False),
        device_id=_stable_device_id(account),
        user_agent=str(prof.get("ua") or ""),
        device_model=str(prof.get("platform") or ""),
        long_pause_chance=float(g("qwen_long_pause_chance", "0.02")),
        min_request_interval=float(g("qwen_min_request_interval", "2.5")),
        daily_request_limit=int(g("qwen_daily_limit", "600")),
        max_turns_per_session=int(g("qwen_max_turns", "80")),
        max_tokens_per_session=int(g("qwen_tokens", "200000")),
        session_store_path=_session_store_path(account),
        proxy=str(account.get("proxy") or ""),
        egress=str(account.get("egress") or "system"),
        account_id=str(account.get("id") or ""),
    )
