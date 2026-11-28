"""工具 profile 注册表：代码内置 + ``data/tool_profiles.json`` 覆盖。

沿用 ``models_config`` 的「内容签名」热加载策略——Windows 下 mtime 精度
不足，用内容长度+哈希兜底。任何异常都回退内置，绝不向外抛。
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from ..paths import user_data_dir
from .profile import BUILTIN_PROFILES, ToolProfile, default_profile, validate_profile

log = logging.getLogger("webai2api.tools.registry")

CONFIG_FILENAME = "tool_profiles.json"

_lock = threading.RLock()
_cached: dict[str, ToolProfile] | None = None
_cached_sig: tuple = ()
_cached_path: Path | None = None


def profiles_path() -> Path:
    return user_data_dir() / CONFIG_FILENAME


def _load() -> dict[str, ToolProfile]:
    global _cached, _cached_sig, _cached_path

    path = profiles_path()
    with _lock:
        try:
            text = path.read_text(encoding="utf-8") if path.exists() else ""
        except OSError as exc:  # noqa: BLE001
            log.warning("工具 profile %s 无法读取: %s", path, exc)
            text = ""
        sig = (len(text), hash(text))
        if _cached is not None and _cached_path == path and sig == _cached_sig:
            return _cached

        merged: dict[str, ToolProfile] = dict(BUILTIN_PROFILES)
        raw: dict = {}
        if text:
            try:
                raw = json.loads(text)
            except Exception as exc:  # noqa: BLE001
                log.warning("工具 profile %s 解析失败，使用内置: %s", path, exc)
                raw = {}
        profiles = raw.get("profiles") if isinstance(raw, dict) else None
        if isinstance(profiles, dict):
            for name, item in profiles.items():
                prov = str(name)
                prof = validate_profile(prov, item)
                if prof is None:
                    # 整条丢弃而不是部分采纳：半对的配置比没配置更难查
                    log.error("工具 profile %s 字段非法，已忽略并沿用内置", prov)
                    continue
                merged[prov] = prof

        _cached = merged
        _cached_sig = sig
        _cached_path = path
        return merged


def get_profile(provider: str) -> ToolProfile:
    return _load().get(str(provider)) or default_profile(str(provider))


def all_profiles() -> dict[str, ToolProfile]:
    return dict(_load())


def reload_profiles() -> dict[str, ToolProfile]:
    global _cached
    with _lock:
        _cached = None
    return _load()
