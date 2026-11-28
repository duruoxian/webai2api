"""自定义站点的账号池：复用 GenericClientPool，provider 由调用方给。"""
from __future__ import annotations

from logging import Logger

from ...store import Store
from ..base import GenericClientPool
from .client import OpenAICompatClient
from .config import OpenAICompatConfig


def build_config(store: Store, account: dict) -> OpenAICompatConfig:
    base = str(account.get("base_url") or "").strip()
    if not base:
        # 让该账号初始化失败并记警告，比默默往错地址发请求好查
        raise ValueError("自定义站点缺少 base_url")
    return OpenAICompatConfig(
        provider=str(account.get("provider") or ""),
        base_url=base,
        api_key=str(account.get("auth_token") or ""),
    )


def build_pool(store: Store, logger: Logger, provider: str) -> GenericClientPool:
    return GenericClientPool(
        store,
        provider,
        logger,
        build_config,
        lambda cfg, lg: OpenAICompatClient(cfg, lg),
    )
