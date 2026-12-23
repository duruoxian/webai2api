"""启动单闸门（设计书 §5.10 bootstrap，P1 交付）。

顺序固定（H-05）：数据目录 → 目录权限 → 单实例锁（幂等）→ 停遗留中继
→ 迁移前快照 → ``migrate()``（Store 构造内的 DDL/ALTER）→ 密钥探针
→ 存量凭据加密 → checkpoint + 每日备份。

``run.py``、``python -m webai2api`` 与 ``create_default_app`` 共用本函数；
每进程只跑一次（模块级缓存），避免一进程两个 Store 连接。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

from .platform import secrets as secrets_mod
from .platform import single_instance
from .platform.paths import chmod_private_file, data_dir, ensure_private_dir

log = logging.getLogger("webai2api.bootstrap")

CURRENT_SCHEMA_VERSION = 2
_ready_store = None


def _warn(logger, msg: str, *args) -> None:
    (logger or log).warning(msg, *args)


def _db_schema_version(db_path: Path) -> int:
    if not db_path.exists():
        return CURRENT_SCHEMA_VERSION
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key='schema_version'"
            ).fetchone()
        finally:
            conn.close()
        return int(str(row[0])) if row else 0
    except Exception:  # noqa: BLE001
        return 0


def _pre_migration_snapshot(db_path: Path, data_dir: Path, logger) -> Path | None:
    """DDL 前复制一致快照；只在「已有库且版本落后」时做。"""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    version = _db_schema_version(db_path)
    if version >= CURRENT_SCHEMA_VERSION:
        return None
    backups = ensure_private_dir(data_dir / "backups")
    dest = backups / f"pre-migrate-{version or 'v1'}-{time.strftime('%Y%m%d-%H%M%S')}.db"
    try:
        src = sqlite3.connect(db_path, timeout=15)
        try:
            dst = sqlite3.connect(dest)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        chmod_private_file(dest)
        logger.info("迁移前快照: %s", dest)
        return dest
    except Exception as exc:  # noqa: BLE001
        logger.error("迁移前快照失败，拒绝继续迁移: %s", exc)
        raise SystemExit(78) from exc


def _stop_leftover_relays(logger) -> None:
    state_dir = data_dir() / "relay_state"
    try:
        if not state_dir.exists() or not any(state_dir.glob("*.json")):
            return
        from .qwen_relay import stop_all_relays

        results = stop_all_relays()
        if results and not all(results.values()):
            _warn(logger, "部分遗留中继未确认退出，保留状态供后续恢复")
        else:
            logger.info("遗留浏览器中继退出已确认")
    except Exception as exc:  # noqa: BLE001
        _warn(logger, "停止遗留中继失败（继续启动）: %s", exc)


def ensure_ready(*, store=None, logger=None):
    """返回就绪的 Store（同一进程内幂等；外部传入 store 时只做校验）。"""
    global _ready_store
    logger = logger or log
    if store is not None:
        return store
    if _ready_store is not None:
        return _ready_store

    root = data_dir()
    ensure_private_dir(root)
    acquire = single_instance.acquire_early()
    if not acquire.acquired:
        raise RuntimeError("另一个 webai2api 实例正在使用同一数据目录")

    st = None
    try:
        _stop_leftover_relays(logger)
        db_path = root / "webai2api.db"
        _pre_migration_snapshot(db_path, root, logger)

        from .store import Store

        st = Store(db_path)
        chmod_private_file(db_path)
        if not st.get_setting("schema_version", ""):
            st.set_setting("schema_version", str(CURRENT_SCHEMA_VERSION))

        try:
            backend = secrets_mod.probe()
            logger.info("凭据加密后端: %s", backend)
        except secrets_mod.SecretsUnavailable as exc:
            logger.error("没有可用的凭据加密后端（退出码 77）: %s", exc)
            raise SystemExit(77) from exc

        try:
            changed = st.encrypt_credentials()
            if changed:
                logger.info("存量明文凭据已加密：%s 列", changed)
        except Exception as exc:  # noqa: BLE001
            _warn(logger, "存量凭据加密失败（继续启动）: %s", exc)

        try:
            st.checkpoint()
            st.auto_backup()
        except Exception as exc:  # noqa: BLE001
            _warn(logger, "启动备份失败（继续启动）: %s", exc)

        _ready_store = st
        return st
    except BaseException:
        try:
            if st is not None:
                st.close()
        finally:
            single_instance.release_all()
        raise


def shutdown_ready(*, store=None, logger=None) -> None:
    """关闭原连接、清除缓存并释放锁；不为退出另开一个 Store。"""
    global _ready_store
    target = store if store is not None else _ready_store
    try:
        if target is not None:
            try:
                target.checkpoint()
            except Exception as exc:  # noqa: BLE001
                _warn(logger, "退出 checkpoint 失败: %s", type(exc).__name__)
            target.close()
    finally:
        if target is _ready_store:
            _ready_store = None
        single_instance.release_all()


def reset_for_tests() -> None:
    """测试用：释放单例缓存与锁句柄。"""
    try:
        shutdown_ready()
    except Exception:  # noqa: BLE001
        pass
