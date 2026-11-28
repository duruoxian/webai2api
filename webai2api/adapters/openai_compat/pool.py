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
    prov = str(account.get("provider") or "")
    # 函数内延迟导入：providers.py 顶层 import 了本包的 build_pool，
    # 顶层互相 import 会在包初始化时炸循环。
    from ...providers import compat_tool_proto

    return OpenAICompatConfig(
        provider=prov,
        base_url=base,
        api_key=str(account.get("auth_token") or ""),
        # 协议改动经面板 toolproto 端点 → registry.refresh() → 本函数重跑，
        # 运行中的池不用重启即按新协议工作
        tool_proto=compat_tool_proto(store, prov),
    )


def build_pool(store: Store, logger: Logger, provider: str) -> GenericClientPool:
    return GenericClientPool(
        store,
        provider,
        logger,
        build_config,
        lambda cfg, lg: OpenAICompatClient(cfg, lg),
    )
