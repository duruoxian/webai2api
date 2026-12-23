"""headless 模式的内部令牌。

Magpie 插件通过 ``WAPI_INTERNAL_TOKEN`` 传值；但被别的启动器漏传、或用户
直接拿窗口版 exe 加 ``--headless`` 跑时，``build_app`` 会抛 ValueError——
窗口版没有控制台，用户看到的就是一个 traceback 弹窗（2026-12-19 实测）。

这里把令牌来源收敛成一处：环境变量 → ``data/internal-token`` → 新生成并写盘。
插件读的是同一个约定位置，所以两种启动方式拿到的是同一个令牌。
"""
from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path

from .platform.paths import internal_token_path, write_private_text

_log = logging.getLogger("webai2api.internal_token")


def _warn(logger, msg: str, *args) -> None:
    (logger or _log).warning(msg, *args)


def resolve(logger=None) -> str:
    """返回可用的内部令牌；环境变量缺省时自愈，绝不返回空串。

    路径固定 ``<WAPI_DATA_DIR>/internal-token``（§5.9 单一 canon），
    写盘 0600/ACL；同一数据目录下插件 spawn 与手工 headless 拿到同一 token。
    """
    env = os.environ.get("WAPI_INTERNAL_TOKEN", "").strip()
    if env:
        return env

    path: Path = internal_token_path()
    try:
        if path.exists():
            existing = path.read_text(encoding="utf-8").strip()
            if existing:
                _warn(logger, "未收到 WAPI_INTERNAL_TOKEN，沿用 %s", path)
                return existing
    except Exception as exc:  # noqa: BLE001
        _warn(logger, "读取 internal-token 失败（将重新生成）: %s", exc)

    token = uuid.uuid4().hex
    try:
        write_private_text(path, token, mode=0o600)
        _warn(logger, "未收到 WAPI_INTERNAL_TOKEN，已生成并写入 %s", path)
    except Exception as exc:  # noqa: BLE001
        _warn(logger, "写入 internal-token 失败（本次用内存令牌）: %s", exc)
    return token