"""Driver 注册表（kind → 实现）。

kind 来自平台能力表（`platform_caps.relay_kind`），不是 provider 名；
未注册的 kind 直接报错，不回落到别的 provider 实现。
"""
from __future__ import annotations

from .base import EVENT_KINDS, Driver, DriverError, DriverUnavailable, NotSupported
from .qwen import QwenDriver
from .yuanbao import YuanbaoDriver

DRIVERS: dict[str, type[Driver]] = {
    QwenDriver.kind: QwenDriver,
    YuanbaoDriver.kind: YuanbaoDriver,
}


def driver_class(kind: str) -> type[Driver]:
    key = str(kind or "").strip().lower()
    if key not in DRIVERS:
        raise KeyError(f"unknown relay kind: {kind!r}")
    return DRIVERS[key]


def get_driver(kind: str) -> Driver:
    return driver_class(kind)()


__all__ = [
    "DRIVERS",
    "EVENT_KINDS",
    "Driver",
    "DriverError",
    "DriverUnavailable",
    "NotSupported",
    "QwenDriver",
    "YuanbaoDriver",
    "driver_class",
    "get_driver",
]
