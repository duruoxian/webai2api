"""开机自启平台层（设计书 §6.2）。

统一三方法 ``enable / disable / is_enabled``（外加 ``toggle`` 与 ``is_available``）：

- Windows：委托既有 ``webai2api.autostart``（HKCU Run）；
- macOS：LaunchAgent plist（``~/Library/LaunchAgents/com.webai2api.app.plist``），
  P6 骨架只提供纯内容构造器，``enable/is_enabled`` 明确降级；
- Linux：XDG autostart（``~/.config/autostart/webai2api.desktop``），同骨架降级。

降级语义：``is_available() -> False``，``is_enabled() -> False``，
``enable()/disable() -> {"ok": False, "supported": False, "reason": "not_implemented", ...}``，
不写用户主目录、不 import 失败、不抛异常。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .capabilities import platform_backend

BACKGROUND_FLAG = "--background"
APP_NAME = "webai2api"
LAUNCH_AGENT_LABEL = "com.webai2api.app"
XDG_DESKTOP_NAME = "webai2api.desktop"


def is_available() -> bool:
    """仅 Windows 且 winreg 可导入时可用；macOS/Linux 在骨架阶段显式降级。"""
    backend = platform_backend()
    if backend != "win32":
        return False
    if os.name != "nt":
        return False
    try:
        import winreg  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def capabilities() -> dict[str, Any]:
    backend = platform_backend()
    return {
        "platform_backend": backend,
        "available": is_available(),
        "mechanism": {
            "win32": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run",
            "darwin": "LaunchAgent plist",
            "linux": "XDG autostart / systemd --user",
        }.get(backend, ""),
        "implemented": backend == "win32" and is_available(),
        "reason": "" if is_available() else "not_implemented",
    }


def _not_supported(reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "supported": False,
        "reason": reason,
        "error": "当前平台开机自启未实现（P6 骨架降级）",
    }


def is_enabled() -> bool:
    if not is_available():
        return False
    from .. import autostart as _win_autostart

    return bool(_win_autostart.is_enabled())


def enable() -> dict[str, Any]:
    if not is_available():
        return _not_supported("not_implemented")
    from .. import autostart as _win_autostart

    return dict(_win_autostart.enable())


def disable() -> dict[str, Any]:
    if not is_available():
        return _not_supported("not_implemented")
    from .. import autostart as _win_autostart

    return dict(_win_autostart.disable())


def toggle() -> dict[str, Any]:
    if not is_available():
        return _not_supported("not_implemented")
    if is_enabled():
        return disable()
    return enable()


# ── 纯内容构造器（P6-b 落盘时复用；测试可离线校验）────────────────

def launch_agent_path(home: Path | str | None = None) -> Path:
    base = Path(home) if home else Path(os.path.expanduser("~"))
    return base / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def launch_agent_plist(program: str, args: list[str] | None = None,
                       *, label: str = LAUNCH_AGENT_LABEL,
                       keep_alive: bool = True) -> str:
    """构造 macOS LaunchAgent plist 文本（纯函数，不写盘）。"""
    argv = [program] + list(args or [BACKGROUND_FLAG])
    items = "\n".join(f"      <string>{_xml_escape(a)}</string>" for a in argv)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"  <key>Label</key><string>{_xml_escape(label)}</string>\n"
        "  <key>ProgramArguments</key>\n"
        "  <array>\n"
        f"{items}\n"
        "  </array>\n"
        "  <key>RunAtLoad</key><true/>\n"
        f"  <key>KeepAlive</key><{'true' if keep_alive else 'false'}/>\n"
        "</dict>\n"
        "</plist>\n"
    )


def xdg_autostart_path(config_home: Path | str | None = None) -> Path:
    base = Path(config_home) if config_home else Path(
        os.environ.get("XDG_CONFIG_HOME") or (Path(os.path.expanduser("~")) / ".config")
    )
    return base / "autostart" / XDG_DESKTOP_NAME


def xdg_desktop_entry(exec_line: str, *, name: str = APP_NAME) -> str:
    """构造 XDG autostart .desktop 文本（纯函数，不写盘）。"""
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={name}\n"
        f"Exec={exec_line}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def _xml_escape(text: str) -> str:
    return (
        str(text).replace("&", "&amp;").replace("<", "&lt;")
        .replace(">", "&gt;").replace('"', "&quot;")
    )


__all__ = [
    "capabilities",
    "disable",
    "enable",
    "is_available",
    "is_enabled",
    "launch_agent_path",
    "launch_agent_plist",
    "toggle",
    "xdg_autostart_path",
    "xdg_desktop_entry",
]
