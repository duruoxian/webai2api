"""系统代理与 TUN 检测平台层（设计书 §6.1.2 / §6.1.4 / §6.2）。

三平台实现：
- Windows：winreg 读 Internet Settings；TUN 用 ``Get-NetRoute`` 最低度量默认路由
  再匹配适配器描述（修 ``egress.py:214-238`` 只看适配器是否存在的误报）；
- macOS：``scutil --proxy`` 读系统代理；TUN 判据为默认路由接口匹配 ``utun\\d+``
  且对端非系统保留地址（遍历全部 ``default`` 行，**不得用 is_private**）；
- Linux：环境变量 / ``gsettings`` 读代理（gsettings 需有会话总线，失败回退环境变量）；
  TUN 看 ``/proc/net/route`` 默认路由接口名。

TUN 检测只用于面板提示，不参与路由与出口决策；探测失败返回
``method='probe_failed'``，不猜。出口模式非法抛 ``EgressUnsupported``
（§6.1.4 不许静默归一），平台不支持该模式同样抛 ``EgressUnsupported``。
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import urllib.request
from typing import Any

from .capabilities import platform_backend

EGRESS_DIRECT = "direct"
EGRESS_SYSTEM = "system"
EGRESS_CUSTOM = "custom"
VALID_EGRESS = (EGRESS_DIRECT, EGRESS_SYSTEM, EGRESS_CUSTOM)

TUN_KEYWORDS = ("mihomo", "clash", "tun", "wintun", "tap-windows", "sing-box", "wireguard")


class EgressUnsupported(RuntimeError):
    """当前平台不支持该浏览器出口模式（code=egress_unsupported_on_platform）。"""

    code = "egress_unsupported_on_platform"


def is_available() -> bool:
    return platform_backend() in ("win32", "darwin", "linux")


def capabilities() -> dict[str, Any]:
    backend = platform_backend()
    return {
        "platform_backend": backend,
        "available": is_available(),
        "mechanism": {
            "win32": "winreg (Internet Settings)",
            "darwin": "scutil --proxy",
            "linux": "环境变量 / gsettings",
        }[backend],
        "tun_detection": {
            "win32": "Get-NetRoute lowest-metric default route + adapter description",
            "darwin": "default route iface utun\\d+ and non-reserved peer",
            "linux": "/proc/net/route default route iface",
        }[backend],
        "browser_egress_modes": sorted(proxy_support()),
        "child_egress_env": sorted(child_egress_env().keys()),
    }


def proxy_support() -> set[str]:
    """浏览器出口模式支持集（§6.1.2）。"""
    backend = platform_backend()
    if backend == "win32":
        return {EGRESS_DIRECT, EGRESS_SYSTEM, EGRESS_CUSTOM}
    # macOS / Linux：仅 system；缺 spike 前 child_egress_env 恒空
    return {EGRESS_SYSTEM}


def proxy_args(egress: str, proxy: str = "", *, backend: str | None = None) -> str:
    """浏览器进程代理参数（仅 Windows WebView2 返回非空）。

    macOS/Linux 且 egress != system → 抛 ``EgressUnsupported``，
    **不许静默退回 system**（§6.1.4）。
    """
    backend = backend or platform_backend()
    mode = (egress or EGRESS_SYSTEM).strip().lower()
    if mode not in VALID_EGRESS:
        # §6.1.4：非法出口字符串必须显式失败，不得静默归一到 system。
        raise EgressUnsupported(
            f"非法浏览器出口模式: {egress!r}（合法值: {list(VALID_EGRESS)}）；"
            "code=egress_unsupported_on_platform"
        )
    if backend != "win32":
        if mode != EGRESS_SYSTEM:
            raise EgressUnsupported(
                f"当前平台（{backend}）浏览器仅支持 system 代理，不支持 {mode}；"
                "code=egress_unsupported_on_platform"
            )
        return ""
    if mode == EGRESS_DIRECT:
        return '--proxy-server="direct://" --proxy-bypass-list=*'
    if mode == EGRESS_CUSTOM:
        from ..proxy import parse_proxy

        px = parse_proxy((proxy or "").strip())
        if px is None:
            return ""
        scheme = "socks5" if px.scheme.startswith("socks") else "http"
        return f'--proxy-server="{scheme}://{px.host}:{px.port}"'
    return ""


def child_egress_env(egress: str = EGRESS_SYSTEM, proxy: str = "",
                     *, backend: str | None = None) -> dict[str, str]:
    """登录/中继子进程的代理环境变量。

    §6.1.2：Linux spike 通过前进/出恒 ``{}``；Windows 由 WebView2 参数负责，
    这里同样返回 ``{}``；macOS 恒空且 egress != system 由 ``proxy_args`` 拦。
    """
    _ = (egress, proxy, backend)  # placeholder until G-L1 spike lands
    return {}


def _env_proxy() -> str:
    try:
        proxies = urllib.request.getproxies()
    except Exception:  # noqa: BLE001
        return ""
    for key in ("https", "http"):
        val = str(proxies.get(key) or "").strip()
        if val:
            return val
    return ""


def _win_registry_proxy() -> tuple[str, str]:
    if os.name != "nt":
        return "", ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            try:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            except OSError:
                enabled = 0
            try:
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            except OSError:
                server = ""
            try:
                override, _ = winreg.QueryValueEx(key, "ProxyOverride")
            except OSError:
                override = ""
    except Exception:  # noqa: BLE001
        return "", ""
    if not enabled:
        return "", override
    text = str(server or "").strip()
    if not text:
        return "", override
    if "=" in text:
        mapping = {}
        for part in text.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                mapping[k.strip().lower()] = v.strip()
        text = mapping.get("https") or mapping.get("http") or ""
    return text, override


def _darwin_scutil_proxy() -> tuple[str, str]:
    if not shutil.which("scutil"):
        return "", ""
    try:
        out = subprocess.run(
            ["scutil", "--proxy"], capture_output=True, text=True, timeout=5,
        ).stdout or ""
    except Exception:  # noqa: BLE001
        return "", ""
    values: dict[str, str] = {}
    for line in out.splitlines():
        m = re.match(r"\s*(\w+)\s*:\s*(.*)", line)
        if m:
            values[m.group(1)] = m.group(2).strip()
    if values.get("HTTPSEnable") == "1":
        host = values.get("HTTPSProxy", "")
        port = values.get("HTTPSPort", "")
        if host and port:
            return f"http://{host}:{port}", ""
    if values.get("HTTPEnable") == "1":
        host = values.get("HTTPProxy", "")
        port = values.get("HTTPPort", "")
        if host and port:
            return f"http://{host}:{port}", ""
    return "", ""


def _linux_gsettings_proxy() -> tuple[str, str]:
    if not shutil.which("gsettings"):
        return "", ""
    try:
        mode = subprocess.run(
            ["gsettings", "get", "org.gnome.system.proxy", "mode"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip().strip("'")
    except Exception:  # noqa: BLE001
        return "", ""
    if mode != "manual":
        return "", ""
    try:
        host = subprocess.run(
            ["gsettings", "get", "org.gnome.system.proxy.https", "host"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip().strip("'")
        port = subprocess.run(
            ["gsettings", "get", "org.gnome.system.proxy.https", "port"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "", ""
    if host and port:
        return f"http://{host}:{port}", ""
    return "", ""


def system_proxy() -> tuple[str, str]:
    """返回 ``(代理URL, 绕过列表)``；空串=未配置。"""
    backend = platform_backend()
    if backend == "win32":
        url, bypass = _win_registry_proxy()
        if not url:
            url = _env_proxy()
        return url, bypass
    if backend == "darwin":
        url, bypass = _darwin_scutil_proxy()
        if not url:
            url = _env_proxy()
        return url, bypass
    url = _env_proxy()
    if not url:
        url, bypass = _linux_gsettings_proxy()
        return url, bypass
    return url, ""


def system_proxy_enabled() -> bool:
    url, _ = system_proxy()
    return bool(url)


# ── TUN 检测（仅面板提示，不参与决策）────────────────────────────

def _tun_keyword(text: str) -> str:
    low = str(text or "").lower()
    for needle in TUN_KEYWORDS:
        if needle in low:
            return needle
    return ""


def _probe_failed(reason: str = "") -> dict[str, Any]:
    return {"detected": False, "interface": "", "keyword": "",
            "method": "probe_failed", "reason": reason}


def _win_get_netroute() -> tuple[str, str]:
    """返回 (默认路由适配器描述, 接口别名)；失败返回 ("", "")。"""
    if not shutil.which("powershell"):
        return "", ""
    ps = (
        "$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue "
        "| Sort-Object RouteMetric | Select-Object -First 1; "
        "if ($r) { $a = Get-NetAdapter -InterfaceIndex $r.ifIndex -ErrorAction SilentlyContinue; "
        "[pscustomobject]@{Description=$a.InterfaceDescription; Alias=$a.Name} "
        "| ConvertTo-Json -Compress }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout or ""
    except Exception:  # noqa: BLE001
        return "", ""
    if not out.strip():
        return "", ""
    try:
        import json

        data = json.loads(out)
    except ValueError:
        return "", ""
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        return "", ""
    return str(data.get("Description") or ""), str(data.get("Alias") or "")


def _darwin_default_routes() -> list[tuple[str, str]] | None:
    """解析 ``netstat -nr -f inet`` 的 default 行 → [(iface, gateway)]；失败 None。"""
    try:
        out = subprocess.run(
            ["netstat", "-nr", "-f", "inet"], capture_output=True, text=True, timeout=5,
        ).stdout or ""
    except Exception:  # noqa: BLE001
        return None
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == "default":
            gateway, iface = parts[1], parts[-1]
            rows.append((iface, gateway))
    return rows


def _darwin_peer_is_reserved(peer: str) -> bool:
    """对端是否为系统保留地址（NOT ``is_private``：198.18.0.1 就是 Clash TUN 对端）。"""
    text = (peer or "").strip()
    if not text or text.startswith("link#") or text.startswith("fe80"):
        return True
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return True
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
        return True
    if addr.version == 4 and str(addr) == "255.255.255.255":
        return True
    return False


def _linux_default_route_iface() -> str | None:
    try:
        with open("/proc/net/route", encoding="utf-8") as fh:
            lines = fh.read().splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) < 4:
            continue
        iface, dest, flags = parts[0], parts[1], parts[2]
        try:
            flag_val = int(flags, 16)
        except ValueError:
            continue
        if dest == "00000000" and (flag_val & 0x1):  # RTF_UP
            return iface
    return ""


def detect_tun() -> dict[str, Any]:
    """检测默认路由是否走 TUN 网卡；失败返回 ``method='probe_failed'``。"""
    backend = platform_backend()
    if backend == "win32":
        desc, alias = _win_get_netroute()
        if not desc and not alias:
            return _probe_failed("no_default_route")
        kw = _tun_keyword(desc) or _tun_keyword(alias)
        return {
            "detected": bool(kw),
            "interface": desc or alias,
            "keyword": kw,
            "method": "windows_get_netroute",
            "reason": "" if kw else "not_tun_adapter",
        }
    if backend == "darwin":
        rows = _darwin_default_routes()
        if rows is None:
            return _probe_failed("netstat_unavailable")
        if not rows:
            return _probe_failed("no_default_route")
        for iface, gateway in rows:
            if re.fullmatch(r"utun\d+", iface) and not _darwin_peer_is_reserved(gateway):
                return {
                    "detected": True,
                    "interface": iface,
                    "keyword": "utun",
                    "peer": gateway,
                    "method": "darwin_default_route",
                    "reason": "",
                }
        return {
            "detected": False,
            "interface": rows[0][0],
            "keyword": "",
            "method": "darwin_default_route",
            "reason": "not_tun_interface",
        }
    iface = _linux_default_route_iface()
    if iface is None:
        return _probe_failed("proc_route_unavailable")
    if not iface:
        return _probe_failed("no_default_route")
    kw = _tun_keyword(iface)
    return {
        "detected": bool(kw),
        "interface": iface,
        "keyword": kw,
        "method": "linux_proc_route",
        "reason": "" if kw else "not_tun_interface",
    }


def detect_tun_interface() -> str:
    """命中关键字（保留 ``tun_note`` 文案）；未命中/失败返回空串。"""
    return str(detect_tun().get("keyword") or "")


__all__ = [
    "EGRESS_CUSTOM",
    "EGRESS_DIRECT",
    "EGRESS_SYSTEM",
    "EgressUnsupported",
    "capabilities",
    "child_egress_env",
    "detect_tun",
    "detect_tun_interface",
    "is_available",
    "proxy_args",
    "proxy_support",
    "system_proxy",
    "system_proxy_enabled",
]
