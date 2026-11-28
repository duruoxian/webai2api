"""通用 OpenAI 兼容站点适配器（面板填地址 + Key 即可接入）。"""
from .client import OpenAICompatClient, OpenAICompatError
from .config import OpenAICompatConfig
from .pool import build_config, build_pool

__all__ = [
    "OpenAICompatClient",
    "OpenAICompatConfig",
    "OpenAICompatError",
    "build_config",
    "build_pool",
]
