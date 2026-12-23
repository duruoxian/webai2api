"""路径工具：同时兼容源码运行与 PyInstaller 打包后的 exe。

- resource_path(...)  只读资源（面板 HTML、wasm 等）→ 打包后位于 _MEIPASS
- user_data_dir()     可写数据（数据库、浏览器 profile）→ 打包后位于 exe 同级 data/
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def _bundle_root() -> Path:
    """只读资源根目录。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    # 源码运行：项目根 = 本文件的上上级
    return Path(__file__).resolve().parent.parent


def resource_path(*parts: str) -> Path:
    return _bundle_root().joinpath(*parts)


def _exe_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _fallback_data_dir() -> Path:
    """exe 目录不可写时（如装在 Program Files）回退到用户本地数据目录。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "webai2api" / "data"


def _writable(d: Path) -> bool:
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def user_data_dir() -> Path:
    """数据目录：优先 exe 同级（便携/开发态），不可写再回退用户本地目录。

    ``WAPI_DATA_DIR`` 可显式覆盖（Magpie 插件用独立数据目录，避免与
    用户手动运行的实例抢单实例锁）。
    """
    override = os.environ.get("WAPI_DATA_DIR", "").strip()
    if override:
        d = Path(override).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        return d
    d = _exe_dir() / "data"
    if _writable(d):
        return d
    alt = _fallback_data_dir()
    alt.mkdir(parents=True, exist_ok=True)
    return alt


def is_link_or_junction(path: Path) -> bool:
    p = Path(path)
    return p.is_symlink() or bool(getattr(p, "is_junction", lambda: False)())


def ensure_private_dir(path: Path) -> Path:
    """创建应用私密目录，不接受把状态写到链接指向的其它位置。"""
    p = Path(path)
    if is_link_or_junction(p):
        raise ValueError("private directory is a link")
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def write_private_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    """独立临时文件 + fsync + replace；失败保留旧内容并清理临时文件。"""
    p = Path(path)
    if is_link_or_junction(p) or is_link_or_junction(p.parent):
        raise ValueError("private state path is a link")
    ensure_private_dir(p.parent)
    fd, name = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=p.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.chmod(tmp, mode)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if is_link_or_junction(p):
            raise ValueError("private state path is a link")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)


def default_wasm_path() -> str:
    """默认 PoW wasm 位置：优先 exe 同级目录（用户可替换），其次打包内。"""
    beside = _exe_dir() / "sha3_wasm_bg.wasm"
    if beside.exists():
        return str(beside)
    bundled = resource_path("sha3_wasm_bg.wasm")
    if bundled.exists():
        return str(bundled)
    return str(beside)
