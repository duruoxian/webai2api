"""路径与权限（设计书 §5.10/§6.2）。

数据目录、数据库、internal-token、relay_state 的私密权限在这里收敛成一处：
POSIX 用 mode（目录 0700 / 文件 0600），Windows 用 icacls 只授当前用户。
``internal_token_path()`` 是 Python 侧唯一公式：``<WAPI_DATA_DIR>/internal-token``，
插件侧必须用同一公式（sidecar.mjs 同步修改）。

``app_support_dir()`` / ``log_dir()`` 是平台落点（§6.2：frozen 包不在 bundle
内写文件）：macOS 走 ``~/Library/Application Support`` 与 ``~/Library/Logs``，
Windows 走 ``%LOCALAPPDATA%``，Linux 走 XDG 数据目录；**``WAPI_DATA_DIR``
环境变量优先**（测试与自定义部署可整体重定向）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_acl_done: set[str] = set()

_APP_NAME = "webai2api"


def _wapi_data_dir() -> str:
    return os.environ.get("WAPI_DATA_DIR", "").strip()


def app_support_dir() -> Path:
    """应用支持目录（不写盘）：配置/缓存/状态等非日志数据的平台落点。"""
    env = _wapi_data_dir()
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~")) / "Library" / "Application Support" / _APP_NAME
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        return Path(base) / _APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path(os.path.expanduser("~")) / ".local" / "share"
    return base / _APP_NAME


def log_dir() -> Path:
    """日志目录（不写盘）：macOS ``~/Library/Logs/webai2api``；WAPI_DATA_DIR
    优先（日志落在 ``<WAPI_DATA_DIR>/logs``）。"""
    env = _wapi_data_dir()
    if env:
        return Path(env) / "logs"
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~")) / "Library" / "Logs" / _APP_NAME
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        return Path(base) / _APP_NAME / "logs"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path(os.path.expanduser("~")) / ".local" / "share"
    return base / _APP_NAME / "logs"


def data_dir() -> Path:
    from ..paths import user_data_dir

    return Path(user_data_dir())


def internal_token_path() -> Path:
    return data_dir() / "internal-token"


def apply_windows_acl(path: Path, *, private: bool = True) -> None:
    """icacls：去掉继承，只给当前用户完全控制（目录加 OI/CI 继承）。

    失败只记不抛——ACL 是加固项，不能把服务启动打挂；POSIX 上直接返回。
    """
    if os.name != "nt":
        return
    key = f"{path}|{private}"
    if key in _acl_done:
        return
    user = os.environ.get("USERNAME", "")
    if not user:
        return
    is_dir = Path(path).is_dir()
    grant = f"{user}:(OI)(CI)F" if is_dir else f"{user}:F"
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
            check=False, capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _acl_done.add(key)
    except Exception:  # noqa: BLE001
        pass


def ensure_private_dir(path: Path, *, mode: int = 0o700) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, mode)
    except OSError:
        pass
    apply_windows_acl(p, private=True)
    return p


def chmod_private_file(path: Path, *, mode: int = 0o600) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    apply_windows_acl(Path(path), private=True)


def write_private_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    """原子写私密文本：临时文件 0600 → replace → 再 chmod + ACL。"""
    p = Path(path)
    ensure_private_dir(p.parent)
    tmp = p.with_name(p.name + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, p)
    chmod_private_file(p, mode=mode)


def platform_id() -> str:
    """CI/资产命名用的 platform_id（win64 / macos-arm64 / macos-x64 / linux-x64）。"""
    import platform

    mach = platform.machine().lower()
    if sys.platform == "win32":
        return "win64"
    if sys.platform == "darwin":
        return "macos-arm64" if mach in ("arm64", "aarch64") else "macos-x64"
    if sys.platform.startswith("linux"):
        return "linux-x64" if mach in ("x86_64", "amd64") else f"linux-{mach}"
    raise ValueError(f"unsupported_platform: {sys.platform}/{mach}")
