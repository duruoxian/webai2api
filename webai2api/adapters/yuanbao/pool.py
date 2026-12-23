"""Explicit client collection, deliberately not registered with ProviderRegistry.

The generic serving pool still requires credential/SSE integration from P3/P5-c.
Do not pretend that its token-based account_ready can serve profile-only accounts.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from logging import Logger

from .client import SessionBusyError, YuanbaoClient, YuanbaoError, YuanbaoHost
from .config import PROVIDER, YuanbaoConfig


class YuanbaoPool:
    provider = PROVIDER

    def __init__(self, *, host_factory: Callable[[str], YuanbaoHost],
                 logger: Logger | None = None) -> None:
        self._host_factory = host_factory
        self.logger = logger
        self._lock = threading.Lock()
        self._clients: dict[str, YuanbaoClient] = {}

    def client_for(self, config: YuanbaoConfig) -> YuanbaoClient:
        """Opt-in only. Never discover accounts, start a host, or rotate one."""
        if not config.enabled:
            raise YuanbaoError("yuanbao channel disabled", status_code=503,
                               code="channel_disabled")
        if not config.account_id.strip():
            raise ValueError("account_id required")
        with self._lock:
            old = self._clients.get(config.account_id)
            if old is not None and old.config == config and not old._closed:
                return old
            if old is not None and old.lease_busy():
                raise SessionBusyError()
            host = self._host_factory(config.account_id)
            client = YuanbaoClient(config, self.logger, host=host)
            if old is not None:
                old.close()
            self._clients[config.account_id] = client
            return client

    def all_busy(self, allowed: set[str] | None = None) -> bool:
        with self._lock:
            clients = [
                client for aid, client in self._clients.items()
                if (not allowed or aid in allowed) and not client._closed
            ]
            return bool(clients) and all(client.lease_busy() for client in clients)

    def close(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            client.close()


def build_pool(*, host_factory: Callable[[str], YuanbaoHost],
               logger: Logger | None = None) -> YuanbaoPool:
    """No default host/factory: the caller must supply the offline bridge seam."""
    return YuanbaoPool(host_factory=host_factory, logger=logger)


def build_web_pool(store, logger: Logger):
    """Serving pool for the browser relay channel (P5)."""
    from ..base import GenericClientPool
    from .config import build_web_config
    from .web_client import YuanbaoWebClient

    return GenericClientPool(
        store, PROVIDER, logger,
        build_config=build_web_config,
        client_factory=lambda cfg, lg: YuanbaoWebClient(cfg, lg),
    )
