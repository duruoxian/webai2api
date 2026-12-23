"""Internal bearer token: explicit environment, then one per data directory.

Never invent an unpersisted fallback: the plugin and manually launched service
must agree on the same token. Error messages do not include token contents.
"""
from __future__ import annotations

import logging
import os
import secrets
import time
from pathlib import Path

from .paths import ensure_private_dir, is_link_or_junction, user_data_dir, write_private_text


def internal_token_path() -> Path:
    return Path(user_data_dir()) / "internal-token"


def _valid(value: str) -> bool:
    return bool(value) and len(value) <= 4096 and not any(c.isspace() or ord(c) < 32 for c in value)


def resolve(logger=None) -> str:
    env = os.environ.get("WAPI_INTERNAL_TOKEN", "").strip()
    if env:
        if not _valid(env):
            raise RuntimeError("内部令牌格式无效")
        return env
    path = internal_token_path()
    log = logger or logging.getLogger("webai2api.internal_token")
    try:
        ensure_private_dir(path.parent)
        if is_link_or_junction(path):
            raise ValueError("internal token path is a link")
        if path.exists():
            token = path.read_text(encoding="utf-8").strip()
            if not _valid(token):
                raise ValueError("invalid persisted internal token")
            return token
        gate = path.with_name(path.name + ".init")
        deadline = time.monotonic() + 5.0
        while True:
            try:
                fd = os.open(gate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                if path.exists():
                    token = path.read_text(encoding="utf-8").strip()
                    if _valid(token):
                        return token
                if time.monotonic() >= deadline:
                    raise RuntimeError("internal token initialization is busy")
                time.sleep(0.05)
        try:
            # Another creator may have published while we acquired the gate.
            if path.exists():
                token = path.read_text(encoding="utf-8").strip()
                if not _valid(token):
                    raise ValueError("invalid persisted internal token")
                return token
            token = secrets.token_hex(24)
            write_private_text(path, token)
            return token
        finally:
            os.close(fd)
            gate.unlink(missing_ok=True)
    except Exception as exc:
        log.warning("内部令牌持久化失败（%s）", type(exc).__name__)
        raise RuntimeError("内部令牌无法安全读取或保存，请检查数据目录权限") from None
