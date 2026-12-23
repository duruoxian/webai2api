"""平台凭据 / 登录 / 中继能力表（设计书 §7.5，单一来源）。

这张表是**代码常量**，不受 `data/models.json` 覆盖：登录门、选号、健康检查、
面板都读同一份。新增平台只在这里加一行，不要在各调用点写 `provider == "x"`。

```
caps_for(platform)          静态能力（未知平台 = 全 False，保持一次性目录旧行为）
effective_caps(platform)    运行期门：非 Windows 把 persist_profile / relay_* 与 False 相与
```
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, replace

# 登录模式
LOGIN_CREDENTIALS = "credentials"
LOGIN_STATE_ONLY = "state_only"

# 后端选择（测试用）：与 platform.capabilities.BACKEND_ENV 同名同值
BACKEND_ENV = "WAPI_PLATFORM_BACKEND"
_BACKEND_TO_OS = {"win32": "win32", "darwin": "darwin", "linux": "linux"}


@dataclass(frozen=True)
class PlatformCaps:
    """一个平台的凭据/登录/中继策略。

    persist_profile        登录结束后保留 profile（中继要复用同一目录）
    relay_profile_lock     登录与宿主互斥占用同一 profile（profile_lock.py）
    login_mode             credentials（抽 token/cookie）| state_only（只验页面登录态）
    relay_kind             中继种类（relay_control 分派键；空 = 无中继）
    relay_single_active    单活跃槽（I1/I2，/chat 第二路 409）
    account_bound          conv_key→account 硬绑定，失败不换号
    conv_hold_s            换 conv_key 的最小间隔（I2）
    session_ttl_s          会话索引 TTL
    max_active             每账号活动会话上限
    """

    persist_profile: bool = False
    relay_profile_lock: bool = False
    login_mode: str = LOGIN_CREDENTIALS
    relay_kind: str = ""
    relay_single_active: bool = False
    account_bound: bool = False
    conv_hold_s: int = 0
    session_ttl_s: int = 0
    max_active: int = 0


PLATFORM_CAPS: dict[str, PlatformCaps] = {
    "deepseek": PlatformCaps(),
    "chatglm": PlatformCaps(),
    "kimi": PlatformCaps(),
    "qwen": PlatformCaps(
        persist_profile=True,
        relay_profile_lock=True,
        relay_kind="qwen",
    ),
    "yuanbao": PlatformCaps(
        persist_profile=True,
        relay_profile_lock=True,
        login_mode=LOGIN_STATE_ONLY,
        relay_kind="yuanbao",
        relay_single_active=True,
        account_bound=True,
        conv_hold_s=120,
        session_ttl_s=43200,
        max_active=1,
    ),
}

_DEFAULT = PlatformCaps()


def caps_for(platform: str) -> PlatformCaps:
    """静态能力；未知平台返回全 False 默认值（不猜、不抛）。"""
    return PLATFORM_CAPS.get(str(platform or "").strip().lower(), _DEFAULT)


def current_os() -> str:
    """当前平台标识（win32 / darwin / linux）；测试可用 WAPI_PLATFORM_BACKEND 覆盖。"""
    env = os.environ.get(BACKEND_ENV, "").strip().lower()
    if env in _BACKEND_TO_OS:
        return _BACKEND_TO_OS[env]
    key = (sys.platform or "").lower()
    if key.startswith("win"):
        return "win32"
    if key.startswith("darwin"):
        return "darwin"
    return "linux"


def effective_caps(platform: str, *, platform_os: str | None = None) -> PlatformCaps:
    """运行期能力：非 Windows 上 profile 保留与中继一律不可用（§7.14）。

    元宝中继 v1 仅 Windows（WebView2）；macOS/Linux 不注册可服务的元宝
    账号，请求由网关既有分支回 503。这里与 False 相与，而不是抛错。
    """
    caps = caps_for(platform)
    os_name = (platform_os or current_os()).lower()
    if os_name == "win32":
        return caps
    return replace(
        caps,
        persist_profile=False,
        relay_profile_lock=False,
        relay_single_active=False,
        relay_kind="",
    )


def relay_kind_for(platform: str) -> str:
    return effective_caps(platform).relay_kind


def login_mode_for(platform: str) -> str:
    return effective_caps(platform).login_mode


__all__ = [
    "BACKEND_ENV",
    "LOGIN_CREDENTIALS",
    "LOGIN_STATE_ONLY",
    "PLATFORM_CAPS",
    "PlatformCaps",
    "caps_for",
    "current_os",
    "effective_caps",
    "login_mode_for",
    "relay_kind_for",
]
