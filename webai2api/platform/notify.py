"""系统通知平台层（设计书 §6.1.4 / §6.2）。

best-effort：三平台都可能被系统丢弃；``notify()`` 返回的 ``delivered=True``
只表示「已提交给后端」，不代表用户看到了。

- Windows：toast 走 PowerShell WinRT 或回退 log_only；
- macOS：NSUserNotification → osascript（argv 传参，不拼脚本）→ log_only；
  不复用 pystray 的 ``_notify``；
- Linux：``notify-send``（无会话总线/命令缺失 → log_only）。

所有平台后端缺失时静默降级为 ``backend="log_only"``，不 raise。
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Any

from .capabilities import platform_backend

log = logging.getLogger("webai2api.platform.notify")

_CREATE_NO_WINDOW = 0x08000000


def is_available() -> bool:
    """是否有可用的系统通知后端（log_only 不算）。"""
    backend = platform_backend()
    if backend == "win32":
        return True  # PowerShell 是系统自带；失败仍会回退 log_only
    if backend == "darwin":
        return bool(shutil.which("osascript"))
    return bool(shutil.which("notify-send"))


def capabilities() -> dict[str, Any]:
    backend = platform_backend()
    return {
        "platform_backend": backend,
        "available": is_available(),
        "chain": {
            "win32": ["windows_toast", "log_only"],
            "darwin": ["nsusernotification", "osascript", "log_only"],
            "linux": ["notify-send", "log_only"],
        }[backend],
        "best_effort": True,
    }


def _log_only(title: str, body: str) -> dict[str, Any]:
    log.info("通知（log_only）: %s | %s", title, body)
    return {"delivered": True, "backend": "log_only"}


def _win_toast(title: str, body: str) -> dict[str, Any] | None:
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] | Out-Null; "
        "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        "$n = $t.GetElementsByTagName('text'); "
        "$n.Item(0).AppendChild($t.CreateTextNode($env:WAPI_NOTIFY_TITLE)) | Out-Null; "
        "$n.Item(1).AppendChild($t.CreateTextNode($env:WAPI_NOTIFY_BODY)) | Out-Null; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('webai2api')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($t))"
    )
    env = dict(**__import__("os").environ)
    env["WAPI_NOTIFY_TITLE"] = title
    env["WAPI_NOTIFY_BODY"] = body
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, timeout=8, env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
        return {"delivered": res.returncode == 0, "backend": "windows_toast"}
    except Exception:  # noqa: BLE001
        return None


def _mac_osascript(title: str, body: str) -> dict[str, Any] | None:
    """osascript argv 传参（不拼脚本，防注入）；不带超时会阻塞。"""
    script = (
        "on run argv\n"
        "  display notification (item 2 of argv) with title (item 1 of argv)\n"
        "end run\n"
    )
    try:
        res = subprocess.run(
            ["osascript", "-e", script, title, body],
            capture_output=True, timeout=8,
        )
        return {"delivered": res.returncode == 0, "backend": "osascript"}
    except Exception:  # noqa: BLE001
        return None


def _linux_notify_send(title: str, body: str) -> dict[str, Any] | None:
    exe = shutil.which("notify-send")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [exe, title, body], capture_output=True, timeout=5,
        )
        return {"delivered": res.returncode == 0, "backend": "notify-send"}
    except Exception:  # noqa: BLE001
        return None


def notify(title: str, body: str = "", *, logger=None) -> dict[str, Any]:
    """发系统通知；后端失败/缺失 → log_only，绝不抛。"""
    t = str(title or "webai2api")
    b = str(body or "")
    backend = platform_backend()
    result: dict[str, Any] | None = None
    try:
        if backend == "win32":
            result = _win_toast(t, b)
        elif backend == "darwin":
            result = _mac_osascript(t, b)
        else:
            result = _linux_notify_send(t, b)
    except Exception:  # noqa: BLE001
        result = None
    if result is None or not result.get("delivered"):
        fallback = _log_only(t, b)
        if result is not None:
            fallback["fallback_from"] = result.get("backend", "")
        result = fallback
    try:
        if logger is not None:
            logger.info("notify: %s (backend=%s)", t, result.get("backend"))
    except Exception:  # noqa: BLE001
        pass
    return result


__all__ = ["capabilities", "is_available", "notify"]
