"""浏览器引擎平台层（设计书 §6.1 / §6.2）。

统一接口：
``open_login / read_cookies / kill_profile_processes / profile_cookie_files /
proxy_support / proxy_args / is_available / probe / select_backend``。

- Windows：保留 WebView2（既有 ``login_webview`` 实现，按需懒导入）；
- macOS：pywebview cocoa（**单账号/整库隔离**：cocoa 固定 ``defaultDataStore``，
  无 ``storage_path``；v1 单账号，任何两个需要浏览器登录态的账号都不能并存）；
- Linux：**WebKitGTK 唯一路线**（不做 Qt 分支）。``WAPI_BROWSER_BACKEND=qt``
  抛 ``UnsupportedBackendError``；``select_backend("auto")`` 解析为 ``"gtk"``。
  入口先调 ``select_backend`` 阻断 pywebview 的 gtk→qt 回退。

``probe()`` 自身**不抛异常**：Linux 有 gi 但缺 webkit typelib 时两级
``gi.require_version("WebKit2", "4.1"/"4.0")`` 包 try/except，失败返回
``reason="engine_missing"``。

变量域：``WAPI_BROWSER_BACKEND ∈ {auto, gtk}``（与 ``WAPI_PLATFORM_BACKEND``
不得混用）；域外抛 ``ValueError``。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .capabilities import platform_backend
from .proxy import EgressUnsupported, proxy_args as _proxy_args, proxy_support as _proxy_support

BROWSER_BACKEND_ENV = "WAPI_BROWSER_BACKEND"
VALID_BROWSER_BACKENDS = ("auto", "gtk")


class UnsupportedBackendError(ValueError):
    """不支持的浏览器后端（例如 Linux 上 ``WAPI_BROWSER_BACKEND=qt``）。"""

    code = "unsupported_browser_backend"


class BrowserUnavailableError(RuntimeError):
    """当前平台没有可用的浏览器引擎（probe().available=False）。"""

    code = "browser_unavailable"


def browser_backend_env() -> str:
    """读取并校验 ``WAPI_BROWSER_BACKEND``。

    ``qt`` 是「域外但已点名拒绝」的后端 → ``UnsupportedBackendError``；
    其余域外值 → ``ValueError``（§6.2）。
    """
    raw = os.environ.get(BROWSER_BACKEND_ENV, "").strip().lower()
    if not raw:
        return "auto"
    if raw == "qt":
        raise UnsupportedBackendError(
            "Linux 仅支持 WebKitGTK 唯一路线，不支持 qt（WAPI_BROWSER_BACKEND=qt）"
        )
    if raw not in VALID_BROWSER_BACKENDS:
        raise ValueError(
            f"{BROWSER_BACKEND_ENV} 取值域外: {raw!r}（允许 {', '.join(VALID_BROWSER_BACKENDS)}）"
        )
    return raw


def select_backend(requested: str | None = None, *, platform: str | None = None) -> str:
    """解析浏览器后端名。

    - win32 → ``"webview2"``
    - darwin → ``"cocoa"``
    - linux → ``"gtk"``（唯一路线；``requested``/env 为 ``qt`` 抛
      ``UnsupportedBackendError``；``auto`` 解析为 ``"gtk"``）
    """
    plat = platform or platform_backend()
    req = (requested if requested is not None else browser_backend_env()) or "auto"
    req = str(req).strip().lower()
    if req not in VALID_BROWSER_BACKENDS:
        if req == "qt":
            raise UnsupportedBackendError(
                "Linux 仅支持 WebKitGTK 唯一路线，不支持 qt（WAPI_BROWSER_BACKEND=qt）"
            )
        raise ValueError(
            f"{BROWSER_BACKEND_ENV} 取值域外: {req!r}（允许 {', '.join(VALID_BROWSER_BACKENDS)}）"
        )
    if plat == "win32":
        return "webview2"
    if plat == "darwin":
        return "cocoa"
    if plat == "linux":
        return "gtk"
    raise ValueError(f"unsupported platform backend: {plat!r}")


def _probe_windows() -> dict[str, Any]:
    available = False
    reason = ""
    try:
        import importlib

        importlib.import_module("webview")
        importlib.import_module("webview.platforms.edgechromium")
        available = True
    except Exception as exc:  # noqa: BLE001
        reason = f"engine_missing: {type(exc).__name__}"
    return {
        "available": available,
        "engine": "webview2",
        "reason": reason,
        "profile_isolation": "per_account" if available else "unavailable",
        "single_account": False,
        "qwen_relay": {
            "supported": bool(available),
            "reason": "" if available else "engine_missing",
            "engine": "webview2",
            "available": bool(available),
        },
    }


def _probe_macos() -> dict[str, Any]:
    available = False
    reason = ""
    try:
        import importlib

        importlib.import_module("webview")
        importlib.import_module("webview.platforms.cocoa")
        available = True
    except Exception as exc:  # noqa: BLE001
        reason = f"engine_missing: {type(exc).__name__}"
    if available:
        # §6.1：cocoa 固定 defaultDataStore，无 storage_path；v1 单账号/整库隔离
        reason = "no_persistent_profile"
    return {
        "available": available,
        "engine": "cocoa",
        "reason": reason,
        "profile_isolation": "whole_store" if available else "unavailable",
        "single_account": True,
        "qwen_relay": {
            "supported": False,       # macOS qwen 中继不进任何阶段（已判否）
            "reason": "no_persistent_profile",
            "engine": "cocoa",
            "available": bool(available),
        },
    }


def _probe_linux() -> dict[str, Any]:
    available = False
    reason = ""
    try:
        import importlib

        gi = importlib.import_module("gi")
    except Exception:  # noqa: BLE001
        return {
            "available": False,
            "engine": "gtk",
            "reason": "engine_missing",
            "detail": "PyGObject (gi) 不可导入；需 python3-gi 与 gir1.2-webkit2-4.1",
            "profile_isolation": "unavailable",
            "single_account": False,
            "qwen_relay": {
                "supported": False, "reason": "engine_missing", "engine": "gtk",
                "available": False,
            },
        }
    try:
        try:
            gi.require_version("WebKit2", "4.1")
        except Exception:  # noqa: BLE001
            gi.require_version("WebKit2", "4.0")
        importlib.import_module("gi.repository.WebKit2")
        importlib.import_module("gi.repository.Gtk")
        available = True
    except Exception as exc:  # noqa: BLE001
        reason = "engine_missing"
    if not available:
        return {
            "available": False,
            "engine": "gtk",
            "reason": reason or "engine_missing",
            "detail": "gi 可导入但缺 WebKit2 typelib（WebKit2 4.1/4.0 均不可用）",
            "profile_isolation": "unavailable",
            "single_account": False,
            "qwen_relay": {
                "supported": False, "reason": "engine_missing", "engine": "gtk",
                "available": False,
            },
        }
    # 有 display 才能开窗口；仅声明，不实际创建
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return {
        "available": True,
        "engine": "gtk",
        "reason": "" if has_display else "no_display",
        "has_display": has_display,
        "profile_isolation": "per_account",
        "single_account": False,
        # G-L1 门：spike 通过前 gtkwebkit2 不进 qwen_relay_engines
        "qwen_relay": {
            "supported": False,
            "reason": "gate_gl1_pending",
            "engine": "gtk",
            "available": True,
        },
    }


def probe() -> dict[str, Any]:
    """能力探测；**自身不抛异常**（任何后端错误都折算为 available=False）。"""
    try:
        backend = platform_backend()
    except Exception:  # noqa: BLE001
        return {
            "available": False, "backend": "unknown", "engine": "",
            "reason": "unsupported_platform", "profile_isolation": "unavailable",
            "single_account": False,
            "qwen_relay": {"supported": False, "reason": "unsupported_platform",
                           "engine": "", "available": False},
            "proxy_support": [],
        }
    try:
        if backend == "win32":
            info = _probe_windows()
        elif backend == "darwin":
            info = _probe_macos()
        else:
            info = _probe_linux()
    except Exception as exc:  # noqa: BLE001
        info = {
            "available": False, "engine": "", "reason": "probe_failed",
            "detail": f"{type(exc).__name__}: {exc}",
            "profile_isolation": "unavailable", "single_account": False,
            "qwen_relay": {"supported": False, "reason": "probe_failed",
                           "engine": "", "available": False},
        }
    info["platform"] = backend
    info["backend"] = {
        "win32": "webview2", "darwin": "cocoa", "linux": "gtk",
    }.get(backend, "")
    try:
        info["proxy_support"] = sorted(_proxy_support())
    except Exception:  # noqa: BLE001
        info["proxy_support"] = []
    return info


def is_available() -> bool:
    return bool(probe().get("available"))


def proxy_support() -> set[str]:
    """浏览器出口模式支持集（§6.1.2：macOS/Linux 仅 ``{system}``）。"""
    return _proxy_support()


def proxy_args(egress: str, proxy: str = "") -> str:
    """浏览器代理参数；非 Windows 且 egress != system 抛 ``EgressUnsupported``。"""
    try:
        return _proxy_args(egress, proxy)
    except EgressUnsupported:
        raise


def _profile_dir(acc_id: str) -> Path:
    from ..paths import user_data_dir

    return Path(user_data_dir()) / "browser_profiles" / str(acc_id)


def profile_cookie_files(acc_id: str) -> list[str]:
    """返回该账号 profile 下已知的 cookie 存储文件（存在的才列出）。

    - Windows/WebView2：``EBWebView/Default/Network/Cookies``
    - Linux/WebKitGTK：``*_data/cookies.sqlite`` 与 ``cookies.sqlite``
    - macOS/cocoa：固定 defaultDataStore，无每账号文件 → 返回空（整库隔离）
    """
    backend = platform_backend()
    if backend == "darwin":
        return []
    root = _profile_dir(acc_id)
    candidates: list[Path] = []
    if backend == "win32":
        candidates = [
            root / "EBWebView" / "Default" / "Network" / "Cookies",
            root / "Default" / "Network" / "Cookies",
            root / "Default" / "Cookies",
        ]
    else:
        candidates = [
            root / "cookies.sqlite",
            root / "website_data" / "cookies.sqlite",
        ]
        try:
            candidates.extend(root.glob("*_data/cookies.sqlite"))
        except OSError:
            pass
    out: list[str] = []
    for c in candidates:
        try:
            if c.exists():
                out.append(str(c))
        except OSError:
            continue
    return out


def read_cookies(acc_id: str) -> dict[str, Any]:
    """读取账号 profile 的 cookie 存储路径声明（不解析二进制库）。

    返回 ``{"ok": bool, "backend": str, "files": [...], "reason": str}``。
    """
    backend = platform_backend()
    if backend == "darwin":
        return {"ok": False, "backend": "cocoa", "files": [],
                "reason": "no_persistent_profile"}
    files = profile_cookie_files(acc_id)
    return {
        "ok": bool(files),
        "backend": {"win32": "webview2", "linux": "gtk"}.get(backend, ""),
        "files": files,
        "reason": "" if files else "no_cookie_store",
    }


def kill_profile_processes(acc_id: str) -> dict[str, Any]:
    """终止占用该账号 profile 的浏览器进程。

    Windows：复用既有 ``login_webview._kill_webview_processes_for``；
    macOS/Linux：骨架阶段降级（返回 ``ok=False, reason="not_implemented"``）。
    """
    backend = platform_backend()
    if backend != "win32":
        return {"ok": False, "backend": backend, "reason": "not_implemented"}
    try:
        from .. import login_webview

        login_webview._kill_webview_processes_for(_profile_dir(acc_id))
        return {"ok": True, "backend": "webview2", "reason": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "backend": "webview2", "reason": f"error: {exc}"}


def open_login(acc_id: str) -> dict[str, Any]:
    """打开登录窗口。

    Windows：复用 ``login_webview.run_webview_login``；
    macOS/Linux：骨架阶段返回降级结果（不抛）。
    """
    backend = platform_backend()
    if backend != "win32":
        info = probe()
        return {
            "ok": False,
            "backend": info.get("backend", ""),
            "reason": "not_implemented" if info.get("available") else info.get("reason", "engine_missing"),
        }
    try:
        from .. import login_webview

        login_webview.run_webview_login(acc_id)
        return {"ok": True, "backend": "webview2", "reason": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "backend": "webview2", "reason": f"error: {exc}"}


def capabilities() -> dict[str, Any]:
    """能力声明（面板/诊断用）。"""
    info = probe()
    isolate = info.get("profile_isolation")
    return {
        "platform": info.get("platform", ""),
        "backend": info.get("backend", ""),
        "available": bool(info.get("available")),
        "engine": info.get("engine", ""),
        "reason": info.get("reason", ""),
        "profile_isolation": isolate,
        "single_account": bool(info.get("single_account")),
        "qwen_relay": info.get("qwen_relay", {}),
        "proxy_support": info.get("proxy_support", []),
        "route": (
            "WebView2" if info.get("platform") == "win32"
            else "pywebview cocoa（单账号/整库隔离）" if info.get("platform") == "darwin"
            else "WebKitGTK 唯一路线（不做 Qt 分支）"
        ),
    }


__all__ = [
    "BROWSER_BACKEND_ENV",
    "BrowserUnavailableError",
    "UnsupportedBackendError",
    "VALID_BROWSER_BACKENDS",
    "browser_backend_env",
    "capabilities",
    "is_available",
    "kill_profile_processes",
    "open_login",
    "probe",
    "profile_cookie_files",
    "proxy_args",
    "proxy_support",
    "read_cookies",
    "select_backend",
]
