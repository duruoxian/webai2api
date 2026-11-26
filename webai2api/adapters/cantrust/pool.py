"""CanTrustAI 账号客户端池。"""
from __future__ import annotations

from logging import Logger

from ..base import GenericClientPool
from ...store import Store
from . import config as ct_config
from .client import CanTrustClient

PROVIDER = "cantrust"


def build_config(store: Store, account: dict) -> ct_config.CanTrustConfig:
    return ct_config.build_config(store, account)


def build_pool(store: Store, logger: Logger) -> GenericClientPool:
    return GenericClientPool(
        store, PROVIDER, logger,
        build_config=build_config,
        client_factory=lambda cfg, lg: CanTrustClient(cfg, lg),
    )
