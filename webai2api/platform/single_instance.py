"""单实例锁（设计书 §6.2）。

- ``acquire_early()`` / ``acquire()`` 拿同一进程内单例：重复调用返回同一句柄，
  不对同一字节区间重复加 ``LK_NBLCK``（会自己锁自己）。
- 跨进程仍用 msvcrt / flock；锁文件固定跟随数据目录
  ``<WAPI_DATA_DIR>/webai2api.lock``。
- ``WAPI_SKIP_LOCK=1`` 仅开发热重载使用；默认不生效于普通启动。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

_lock = threading.RLock()
_handle: "LockHandle | None" = None


class LockHandle:
    def __init__(self, path: Path, fh, *, acquired: bool) -> None:
        self.path = path
        self._fh = fh
        self.acquired = acquired
        self._released = False

    def release(self) -> None:
        with _lock:
            if self._released:
                return
            self._released = True
            try:
                if self._fh is not None:
                    self._fh.close()
            except Exception:  # noqa: BLE001
                pass


def _try_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            # a+ opens at EOF. Match the desktop updater's byte-zero lock
            # even if an older installation left content in the file.
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh, True
    except OSError:
        try:
            fh.close()
        except Exception:  # noqa: BLE001
            pass
        return None, False


def acquire_early(*, skip: bool | None = None) -> LockHandle:
    global _handle
    with _lock:
        if _handle is not None:
            return _handle
        if skip is None:
            skip = os.environ.get("WAPI_SKIP_LOCK", "") == "1"
        from .paths import data_dir

        path = Path(data_dir()) / "webai2api.lock"
        if skip:
            _handle = LockHandle(path, None, acquired=True)
            return _handle
        fh, ok = _try_lock(path)
        _handle = LockHandle(path, fh, acquired=ok)
        return _handle


def acquire() -> LockHandle:
    return acquire_early()


def release_all() -> None:
    global _handle
    with _lock:
        if _handle is not None:
            _handle.release()
            _handle = None
