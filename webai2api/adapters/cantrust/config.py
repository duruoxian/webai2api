"""CanTrustAI 适配器配置。

CanTrustAI 是标准 OpenAI 兼容网关，但有两个硬限制（实测 2026-11-26）：
- 拒绝任何 content 为空的消息（agent 工具轮的标准形态）；
- 拒绝 role=tool 消息，且不支持真正产出 tool_calls。

因此本适配器把它当「纯文本 API」用：工具清单注入 system prompt，
模型输出标记文本，再由 tool_bridge 解析成标准 tool_calls。
"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_BASE_URL = "https://api.cantrustai.xyz/v1"

# ct- 前缀的网关模型名 → 上游 CanTrustAI 的真实模型 ID
MODEL_MAP: dict[str, str] = {
    "ct-deepseek-v4.1-flash": "deepseek/deepseek-v4.1-flash",
    "ct-glm-5.3-flash": "z-ai/glm-5.3-flash",
    "ct-claude-haiku-5.5": "anthropic/claude-haiku-5.5",
    "ct-gpt-6-luna": "openai/gpt-6-luna",
    "ct-mimo-v2.6-flash": "xiaomi/mimo-v2.6-flash",
    "ct-hy3": "tencent/hy3",
}

# 网关对外模型名（ct- 前缀），与 MODEL_MAP 的 key 一致
GATEWAY_MODELS: list[str] = list(MODEL_MAP.keys())


@dataclass(slots=True)
class CanTrustConfig:
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    default_model: str = "ct-deepseek-v4.1-flash"
    request_timeout: int = 180
    daily_request_limit: int = 1000
    proxy: str = ""
    egress: str = "system"

    def upstream_model(self, model: str | None) -> str:
        """网关模型名 → 上游模型 ID；未映射的原样透传（允许自定义）。"""
        m = (model or "").strip()
        return MODEL_MAP.get(m, m or self.default_model).strip()

    @property
    def chat_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/chat/completions"


def build_config(store, account: dict) -> CanTrustConfig:
    """按账号 + 全局设置构造配置。API Key 存在账号的 auth_token 里。"""
    def g(key: str, default: str) -> str:
        return store.get_setting(key, default)

    return CanTrustConfig(
        base_url=g("cantrust_base_url", DEFAULT_BASE_URL).rstrip("/"),
        api_key=str(account.get("auth_token") or "").strip(),
        default_model=g("cantrust_default_model", "ct-deepseek-v4.1-flash"),
        request_timeout=int(g("cantrust_timeout", "180")),
        daily_request_limit=int(g("cantrust_daily_limit", "1000")),
        proxy=str(account.get("proxy") or ""),
        egress=str(account.get("egress") or "system"),
    )
