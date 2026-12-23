"""平台能力矩阵（设计书 §6.1 / §6.2 的 ``PLATFORM_CAPABILITIES`` 唯一源）。

每格是一个 ``{"status": "target" | "current", ...}`` 字典：
- ``target``：§6.1 目标矩阵（文档与 CI 比对用）；
- ``current``：当前代码真实具备的能力（面板与 ``/state.network`` 只展示它）。

本模块只放数据与纯函数，**不 import** 任何平台后端（pywebview/gi/winreg），
因此在任意平台上都能导入。``scripts/export_platform_capabilities.py --check``
用 ``export_json()`` 生成稳定 JSON 并与入库基准比对。

状态取值：
- ``supported``：Windows 目标态均为 supported，macOS/Linux 按 §6.1 标注；
- ``degraded``：能跑但能力受限（例如 macOS 单账号/整库隔离）；
- ``unsupported``：当前平台不提供该能力（只是声明，调用方必须优雅降级）。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any

SCHEMA_VERSION = 1

PLATFORMS = ("windows", "macos", "linux")

# §6.2：平台后端选择（测试用）；与浏览器后端变量 WAPI_BROWSER_BACKEND 不得混用
BACKEND_ENV = "WAPI_PLATFORM_BACKEND"
VALID_BACKENDS = ("win32", "darwin", "linux")

# 能力键（与 §6.1 矩阵行一一对应；新增必须先改设计书）
CAPABILITY_KEYS = (
    "source_api_service",
    "desktop_package",
    "tray",
    "autostart",
    "browser_login",
    "profile_isolation",
    "qwen_relay",
    "qwen_direct",
    "yuanbao_relay",
    "browser_egress",
    "http_egress",
    "sidecar",
)

# 每格值：status / level / note；status ∈ {"target", "current"}
_CAP: dict[str, dict[str, dict[str, Any]]] = {
    "windows": {
        "source_api_service": {"status": "target", "level": "supported", "note": "P-5"},
        "desktop_package": {"status": "target", "level": "supported", "note": "onedir + zip"},
        "tray": {"status": "target", "level": "supported", "note": "pystray win32"},
        "autostart": {"status": "target", "level": "supported", "note": "HKCU Run"},
        "browser_login": {"status": "target", "level": "supported", "note": "WebView2"},
        "profile_isolation": {"status": "target", "level": "supported", "note": "storage_path 生效"},
        "qwen_relay": {"status": "target", "level": "supported", "note": "能力探测为真时"},
        "qwen_direct": {"status": "target", "level": "supported", "note": "纯 HTTP"},
        "yuanbao_relay": {"status": "target", "level": "supported", "note": "v1 是（WebView2）"},
        "browser_egress": {
            "status": "target", "level": "supported",
            "modes": ["direct", "system", "custom"],
            "note": "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
        },
        "http_egress": {
            "status": "target", "level": "supported",
            "modes": ["direct", "system", "custom"],
        },
        "sidecar": {"status": "target", "level": "supported", "platform_id": "win64"},
    },
    "macos": {
        "source_api_service": {"status": "target", "level": "supported", "note": "CI 验证"},
        "desktop_package": {"status": "target", "level": "supported", "note": ".app/.dmg（决策 D1）"},
        "tray": {"status": "target", "level": "supported", "note": "cocoa 菜单栏（LSUIElement）"},
        "autostart": {"status": "target", "level": "supported", "note": "LaunchAgent plist"},
        "browser_login": {"status": "target", "level": "supported", "note": "WKWebView（pywebview cocoa）"},
        "profile_isolation": {
            "status": "target", "level": "degraded",
            "note": "cocoa 固定 defaultDataStore；v1 单账号/整库隔离",
        },
        "qwen_relay": {
            "status": "target", "level": "unsupported",
            "reason": "no_persistent_profile", "available": True, "engine": "cocoa",
        },
        "qwen_direct": {"status": "target", "level": "supported", "note": "纯 HTTP"},
        "yuanbao_relay": {
            "status": "target", "level": "unsupported",
            "note": "无可用账号 → 503 unavailable",
        },
        "browser_egress": {
            "status": "target", "level": "degraded",
            "modes": ["system"],
            "note": "proxy_support() 返回 {system}；egress=custom 报 egress_unsupported_on_platform",
        },
        "http_egress": {
            "status": "target", "level": "supported",
            "modes": ["direct", "system", "custom"],
        },
        "sidecar": {
            "status": "target", "level": "supported",
            "platform_ids": ["macos-arm64", "macos-x64"],
        },
    },
    "linux": {
        "source_api_service": {"status": "target", "level": "supported", "note": "CI 验证；仅 Ubuntu 24.04"},
        "desktop_package": {
            "status": "target", "level": "supported",
            "note": "onedir + zip；deb 元数据占位（另发）",
        },
        "tray": {
            "status": "target", "level": "degraded",
            "note": "appindicator/gtk（GNOME 无托盘区则无托盘、服务不停）",
        },
        "autostart": {"status": "target", "level": "supported", "note": "XDG autostart / systemd --user"},
        "browser_login": {
            "status": "target", "level": "supported",
            "note": "WebKitGTK 唯一路线（不做 Qt 分支）",
        },
        "profile_isolation": {"status": "target", "level": "supported", "note": "gtk WebsiteDataManager base_data_directory"},
        "qwen_relay": {
            "status": "target", "level": "unsupported",
            "note": "条件（门 G-L1：WebKitGTK + display + gtkwebkit2 ∈ qwen_relay_engines）；spike 通过前不支持",
            "reason": "gate_gl1_pending",
        },
        "qwen_direct": {"status": "target", "level": "supported", "note": "纯 HTTP；成功率受风控影响【待验证】"},
        "yuanbao_relay": {"status": "target", "level": "unsupported", "note": "同 macOS"},
        "browser_egress": {
            "status": "target", "level": "degraded",
            "modes": ["system"],
            "note": "spike 通过前 proxy_support()={system}，child_egress_env()={}",
        },
        "http_egress": {
            "status": "target", "level": "supported",
            "modes": ["direct", "system", "custom"],
        },
        "sidecar": {"status": "target", "level": "supported", "platform_id": "linux-x64"},
    },
}

# 当前态（P6 骨架落地时的真实能力；非 Windows 一律显式降级）
_CURRENT: dict[str, dict[str, dict[str, Any]]] = {
    "windows": {
        k: {"status": "current", "level": "supported", "note": "P1/P6-a 已有实现"}
        for k in (
            "source_api_service", "desktop_package", "tray", "autostart",
            "browser_login", "profile_isolation", "qwen_relay", "qwen_direct",
            "yuanbao_relay", "browser_egress", "http_egress", "sidecar",
        )
    },
    "macos": {
        "source_api_service": {"status": "current", "level": "degraded", "note": "未在 runner 验证"},
        "desktop_package": {"status": "current", "level": "degraded", "note": "needs-runner"},
        "tray": {"status": "current", "level": "unsupported", "note": "backend_missing → run_tray 返回 False"},
        "autostart": {"status": "current", "level": "unsupported", "note": "launchagent 占位降级"},
        "browser_login": {"status": "current", "level": "degraded", "note": "cocoa 单账号；probe 可用性待 runner"},
        "profile_isolation": {"status": "current", "level": "degraded", "note": "整库隔离"},
        "qwen_relay": {"status": "current", "level": "unsupported", "note": "no_persistent_profile"},
        "qwen_direct": {"status": "current", "level": "degraded", "note": "未验证"},
        "yuanbao_relay": {"status": "current", "level": "unsupported", "note": "未实现"},
        "browser_egress": {"status": "current", "level": "degraded", "modes": ["system"]},
        "http_egress": {"status": "current", "level": "degraded", "modes": ["direct", "system", "custom"]},
        "sidecar": {"status": "current", "level": "degraded", "note": "needs-runner"},
    },
    "linux": {
        "source_api_service": {"status": "current", "level": "degraded", "note": "未在 runner 验证"},
        "desktop_package": {"status": "current", "level": "degraded", "note": "needs-runner"},
        "tray": {"status": "current", "level": "unsupported", "note": "backend_missing → run_tray 返回 False"},
        "autostart": {"status": "current", "level": "unsupported", "note": "xdg 占位降级"},
        "browser_login": {"status": "current", "level": "degraded", "note": "WebKitGTK 单一路线；gi 缺失→engine_missing"},
        "profile_isolation": {"status": "current", "level": "degraded", "note": "待 runner"},
        "qwen_relay": {"status": "current", "level": "unsupported", "note": "gate_gl1_pending"},
        "qwen_direct": {"status": "current", "level": "degraded", "note": "未验证"},
        "yuanbao_relay": {"status": "current", "level": "unsupported", "note": "未实现"},
        "browser_egress": {"status": "current", "level": "degraded", "modes": ["system"]},
        "http_egress": {"status": "current", "level": "degraded", "modes": ["direct", "system", "custom"]},
        "sidecar": {"status": "current", "level": "degraded", "note": "needs-runner"},
    },
}


def _merge(status_table: dict[str, dict[str, dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    return {
        plat: {key: dict(status_table[plat][key]) for key in CAPABILITY_KEYS}
        for plat in PLATFORMS
    }


PLATFORM_CAPABILITIES: dict[str, dict[str, Any]] = {
    "schema_version": SCHEMA_VERSION,
    "platforms": list(PLATFORMS),
    "capabilities": list(CAPABILITY_KEYS),
    "target": _merge(_CAP),
    "current": _merge(_CURRENT),
}


def platform_backend() -> str:
    """当前平台后端：``WAPI_PLATFORM_BACKEND`` 显式优先，否则按 ``sys.platform``。

    取值域 {win32, darwin, linux}；域外抛 ``ValueError``（§6.2）。
    """
    raw = os.environ.get(BACKEND_ENV, "").strip().lower()
    if raw:
        if raw not in VALID_BACKENDS:
            raise ValueError(
                f"{BACKEND_ENV} 取值域外: {raw!r}（允许 {', '.join(VALID_BACKENDS)}）"
            )
        return raw
    if sys.platform == "win32":
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    raise ValueError(f"unsupported platform: {sys.platform!r}（允许 win32/darwin/linux）")


def current_platform() -> str:
    """把 ``platform_backend()`` 归一成 windows/macos/linux 键名。"""
    return normalize_platform(platform_backend())


def normalize_platform(name: str | None) -> str:
    """把 ``sys.platform`` / ``WAPI_PLATFORM_BACKEND`` 值归一成 windows/macos/linux。"""
    value = str(name or "").strip().lower()
    if value in ("win32", "windows", "nt"):
        return "windows"
    if value in ("darwin", "macos", "mac"):
        return "macos"
    if value in ("linux", "linux2"):
        return "linux"
    raise ValueError(f"unsupported platform backend: {name!r}")


def capability(platform: str, key: str, *, status: str = "target") -> dict[str, Any]:
    """取单格；未知平台/能力抛 ``KeyError``（拼写错误必须暴露）。"""
    plat = normalize_platform(platform)
    if key not in CAPABILITY_KEYS:
        raise KeyError(f"unknown capability: {key!r}")
    if status not in ("target", "current"):
        raise ValueError(f"status must be target|current, got {status!r}")
    return dict(PLATFORM_CAPABILITIES[status][plat][key])


def is_supported(platform: str, key: str, *, status: str = "current") -> bool:
    return capability(platform, key, status=status).get("level") != "unsupported"


def export_json(*, indent: int = 2, sort_keys: bool = True) -> str:
    """稳定 JSON（键排序、固定换行、末尾换行），供 CI 比对。"""
    return json.dumps(PLATFORM_CAPABILITIES, ensure_ascii=False, indent=indent,
                      sort_keys=sort_keys) + "\n"


__all__ = [
    "BACKEND_ENV",
    "CAPABILITY_KEYS",
    "PLATFORMS",
    "PLATFORM_CAPABILITIES",
    "SCHEMA_VERSION",
    "VALID_BACKENDS",
    "capability",
    "current_platform",
    "export_json",
    "is_supported",
    "normalize_platform",
    "platform_backend",
]
