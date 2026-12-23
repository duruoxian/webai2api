"""Opt-in, unregistered Yuanbao webpage adapter scaffold (Phase 0 blocked)."""
from .client import (
    AbortResult,
    ModelUnmapped,
    SessionBusyError,
    YuanbaoClient,
    YuanbaoError,
    YuanbaoSession,
    map_yuanbao_event,
)
from .config import MAX_INFLIGHT_PER_ACCOUNT, YuanbaoConfig

__all__ = [
    "AbortResult",
    "MAX_INFLIGHT_PER_ACCOUNT",
    "ModelUnmapped",
    "SessionBusyError",
    "YuanbaoClient",
    "YuanbaoConfig",
    "YuanbaoError",
    "YuanbaoSession",
    "map_yuanbao_event",
]
