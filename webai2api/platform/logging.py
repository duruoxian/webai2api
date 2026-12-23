"""日志初始化平台层（设计书 §6.2）。

源码、headless、exe 共用初始化：写文件并打印路径，轮转 10MB × 3 份。
``single_instance``/``logging`` 用返回值与异常表达可用性，**不硬造 is_available()**（§6.2）。

- Windows 源码/打包：日志在可写目录（exe 同级或数据目录）；
- macOS（frozen）：日志走 ``paths.log_dir()``，不在 bundle 内写文件；
- Linux：与 macOS 同（``paths.log_dir()`` 后端按 XDG/AppSupport 落点）。

本模块是 P6 骨架：新入口可直接用 ``init_logging()``；既有 ``run.py`` 的
``_open_log``/``_LogSink`` 迁移在 P6-a 后由对应补丁统一替换，本骨架不改运行路径。
"""
from __future__ import annotations

import logging
import os
import sys
from logging import Logger
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from .capabilities import platform_backend

MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 3


def log_dir() -> Path:
    """日志目录（不写盘）：统一走 ``platform.paths.log_dir()``（§6.2 平台落点，
    macOS ``~/Library/Logs/webai2api``，``WAPI_DATA_DIR`` 优先）；
    path 层不可用时回退 frozen 可执行文件同级 / 仓库根。"""
    try:
        from . import paths as _ppaths

        return Path(_ppaths.log_dir())
    except Exception:  # noqa: BLE001
        pass
    if getattr(sys, "frozen", False):
        backend = platform_backend()
        if backend == "darwin":
            return Path(os.path.expanduser("~")) / "Library" / "Logs" / "webai2api"
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def log_path() -> Path:
    return log_dir() / "webai2api.log"


class LogSink:
    """windowed exe 的 stdout/stderr 兜底：写进**轮转 handler** 的当前流。

    与 run.py 的 ``_LogSink`` 同语义：绝不调 handler.emit/flush（防同线程死锁），
    只写底层 stream 并 flush；线程锁 + 重入标志防交错。
    """

    def __init__(self, handler) -> None:
        self._h = handler
        self._busy = False
        import threading

        self._lk = threading.Lock()

    def write(self, s: str) -> None:
        if not s or not s.strip():
            return
        with self._lk:
            if self._busy:
                return
            self._busy = True
        try:
            st = self._h.stream
            if st is not None and not st.closed:
                st.write(s if s.endswith("\n") else s + "\n")
                st.flush()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._busy = False

    def flush(self) -> None:
        try:
            st = self._h.stream
            if st is not None and not st.closed:
                st.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self) -> bool:
        return False


def open_log_handler(directory: str | Path) -> RotatingFileHandler:
    """尝试在 ``directory`` 写日志；无权限时依次回退数据目录与用户目录。"""
    candidates = [Path(directory)]
    try:
        from ..paths import user_data_dir

        candidates.append(Path(user_data_dir()))
    except Exception:  # noqa: BLE001
        pass
    candidates.append(
        Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))) / "webai2api"
    )
    last_exc: BaseException | None = None
    for d in candidates:
        try:
            d.mkdir(parents=True, exist_ok=True)
            return RotatingFileHandler(
                d / "webai2api.log", maxBytes=MAX_BYTES,
                backupCount=BACKUP_COUNT, encoding="utf-8",
            )
        except OSError as exc:
            last_exc = exc
    raise RuntimeError(f"无法创建日志文件: {last_exc}")


def capabilities() -> dict[str, Any]:
    """能力声明（注意：不提供 ``is_available()``，§6.2 用返回值与异常表达可用性）。"""
    return {
        "platform_backend": platform_backend(),
        "available": True,
        "mechanism": "RotatingFileHandler（10MB × 3）+ LogSink",
        "log_dir": str(log_dir()),
        "log_path": str(log_path()),
    }


def init_logging(*, directory: str | Path | None = None,
                 level: int = logging.INFO,
                 logger: Logger | None = None) -> dict[str, Any]:
    """初始化根日志：轮转文件 handler + 打印路径。

    返回 ``{"ok": bool, "handler": handler|None, "path": "...", "error": "..."}``；
    失败不抛（日志是辅助项，不能把服务启动打挂）。
    """
    target = Path(directory) if directory else log_dir()
    try:
        handler = open_log_handler(target)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "handler": None, "path": "", "error": str(exc)}
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers = [handler]
    if sys.stdout is None:
        sys.stdout = LogSink(handler)  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = LogSink(handler)  # type: ignore[assignment]
    path = str(getattr(handler, "baseFilename", target / "webai2api.log"))
    (logger or logging.getLogger("webai2api.platform.logging")).info("日志文件: %s", path)
    return {"ok": True, "handler": handler, "path": path, "error": ""}


__all__ = [
    "BACKUP_COUNT",
    "LogSink",
    "MAX_BYTES",
    "capabilities",
    "init_logging",
    "log_dir",
    "log_path",
    "open_log_handler",
]
