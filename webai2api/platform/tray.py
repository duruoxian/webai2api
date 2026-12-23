"""系统托盘平台层（设计书 §6.2）。

- Windows：委托既有 ``webai2api.tray``（pystray win32），行为不变；
- macOS / Linux：以「后端可导入」判断可用性（pystray 的 darwin / appindicator /
  gtk / xorg 后端），不可导入时 ``is_available()`` 返回 False、``run_tray()``
  返回 False（服务继续），**不 raise、不 import 失败**。

真实 macOS 菜单栏 / Linux appindicator 实现属 P6-b；本文件是 P6 骨架：
接口与降级已就位，平台后端可导入时仍按未实现降级（返回 False，日志说明）。
"""
from __future__ import annotations

import importlib
from logging import Logger
from typing import Any

from .capabilities import platform_backend

# pystray 各平台后端模块（「后端可导入」判据，不用 os.name）
_BACKEND_MODULES: dict[str, tuple[str, ...]] = {
    "win32": ("pystray._win32",),
    "darwin": ("pystray._darwin",),
    "linux": ("pystray._appindicator", "pystray._gtk", "pystray._xorg"),
}


def _backend_importable(backend: str) -> str:
    """返回第一个可导入的 pystray 后端模块名；都不可导入返回空串。"""
    for mod in _BACKEND_MODULES.get(backend, ()):
        try:
            importlib.import_module(mod)
            return mod
        except Exception:  # noqa: BLE001 - 缺依赖即不可用，不向上抛
            continue
    return ""


def is_available() -> bool:
    """当前平台后端是否有可导入的托盘实现。"""
    backend = platform_backend()
    if backend == "win32":
        # Windows：既有实现要求 pystray + PIL 都可导入
        try:
            importlib.import_module("pystray")
            importlib.import_module("PIL.Image")
        except Exception:  # noqa: BLE001
            return False
        return bool(_backend_importable("win32"))
    # macOS/Linux：骨架阶段仅探测后端是否可导入（真实实现 P6-b）
    return bool(_backend_importable(backend))


def capabilities() -> dict[str, Any]:
    """能力声明（面板/诊断用）。"""
    backend = platform_backend()
    mod = _backend_importable(backend)
    return {
        "platform_backend": backend,
        "available": is_available(),
        "backend_module": mod,
        "implemented": backend == "win32" and bool(mod),
        "note": (
            "pystray win32"
            if backend == "win32"
            else ("cocoa 菜单栏（P6-b）" if backend == "darwin"
                  else "appindicator/gtk（GNOME 无托盘区则无托盘、服务不停；P6-b）")
        ),
    }


def _degrade_reason(backend: str) -> str:
    if not _backend_importable(backend):
        return "backend_missing"
    return "not_implemented"


def run_tray(admin_url: str, base_url: str, logger: Logger) -> bool:
    """阻塞式托盘主循环。

    返回 True = 用户点了「退出」；False = 托盘不可用/被禁用（调用方保持服务）。
    """
    backend = platform_backend()
    if backend == "win32":
        from .. import tray as _win_tray

        return bool(_win_tray.run_tray(admin_url, base_url, logger))
    reason = _degrade_reason(backend)
    try:
        logger.warning("托盘不可用（platform=%s reason=%s）；服务继续在后台运行",
                       backend, reason)
    except Exception:  # noqa: BLE001
        pass
    return False


def start_tray(admin_url: str, logger: Logger) -> None:
    """兼容旧调用：线程式启动托盘。不可用时静默返回（不 raise）。"""
    backend = platform_backend()
    if backend == "win32":
        from .. import tray as _win_tray

        _win_tray.start_tray(admin_url, logger)
        return
    reason = _degrade_reason(backend)
    try:
        logger.info("托盘未启动（platform=%s reason=%s）", backend, reason)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["capabilities", "is_available", "run_tray", "start_tray"]
