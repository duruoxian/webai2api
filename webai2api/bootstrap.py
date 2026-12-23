"""Shared startup/shutdown gate for the standalone desktop and module entrypoints."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from .paths import user_data_dir

log = logging.getLogger("webai2api.bootstrap")
_ready_store = None
_lock_file = None
_gate = threading.RLock()


def _release_lock() -> None:
    global _lock_file
    if _lock_file is not None:
        _lock_file.close()
        _lock_file = None


def _acquire_lock(root: Path) -> None:
    global _lock_file
    if _lock_file is not None:
        return
    handle = open(root / "webai2api.lock", "a+", encoding="utf-8")
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError("另一个 webai2api 实例正在使用同一数据目录") from exc
    _lock_file = handle


def _pre_migration_snapshot(db_path: Path, root: Path, logger) -> Path | None:
    """Use SQLite's consistent backup before Store can execute schema changes."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    directory = root / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"pre-migrate-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.db"
    source = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=15)
    try:
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass
    logger.info("迁移前快照: %s", destination)
    return destination


def ensure_ready(*, store=None, logger=None):
    global _ready_store
    if store is not None:
        return store
    logger = logger or log
    with _gate:
        if _ready_store is not None:
            return _ready_store
        root = Path(user_data_dir()).resolve()
        root.mkdir(parents=True, exist_ok=True)
        _acquire_lock(root)
        opened = None
        try:
            # Old state can request authenticated HTTP shutdown, but cannot
            # authorize terminating an arbitrary process from a persisted PID.
            from .qwen_relay import stop_all_relays

            results = stop_all_relays()
            if results and not all(results.values()):
                logger.warning("部分遗留中继未确认退出，保留状态且不复用其 profile")
            _pre_migration_snapshot(root / "webai2api.db", root, logger)
            from .store import Store

            opened = Store(root / "webai2api.db")
            try:
                opened.checkpoint()
                opened.auto_backup()
            except Exception as exc:  # noqa: BLE001
                logger.warning("启动备份失败: %s", type(exc).__name__)
            _ready_store = opened
            return opened
        except BaseException:
            try:
                if opened is not None:
                    opened.close()
            finally:
                _release_lock()
            raise


def shutdown_ready(*, store=None, logger=None) -> None:
    global _ready_store
    with _gate:
        target = store if store is not None else _ready_store
        try:
            if target is not None:
                try:
                    target.checkpoint()
                except Exception as exc:  # noqa: BLE001
                    (logger or log).warning("退出 checkpoint 失败: %s", type(exc).__name__)
                target.close()
        finally:
            if target is _ready_store:
                _ready_store = None
            _release_lock()


def reset_for_tests() -> None:
    shutdown_ready()
