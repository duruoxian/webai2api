"""录制式站点的账号池：GenericClientPool + GenericPseudoClient(RecordedTransport)。"""
from __future__ import annotations

import json
from logging import Logger

from ..base import GenericClientPool
from ...store import Store
from .client import RecordedPseudoClient, RecordedTransport, validate_profile
from .config import RecordedConfig


def account_recording(account: dict) -> dict | None:
    """账号行 profile 列 → recording dict；缺 / 坏 / 非对象 → None。

    profile 列存量兼容字符串或 dict（Task 1 起新增 dict 直写）。
    """
    raw = account.get("profile")
    if isinstance(raw, dict):
        prof = raw
    else:
        try:
            prof = json.loads(str(raw or "{}"))
        except Exception:  # noqa: BLE001
            return None
    if not isinstance(prof, dict):
        return None
    rec = prof.get("recording")
    return rec if isinstance(rec, dict) else None


def build_config(store: Store, account: dict) -> RecordedConfig:
    """池按账号行建配置（签名与 GenericClientPool 约定对齐）。

    账号缺录制配置 → raise：_sync 会记「账号初始化失败」警告并跳过该账号，
    不拖垮池里其它正常账号。
    """
    rec = account_recording(account)
    if rec is None:
        raise ValueError(f"账号 {account.get('name')} 缺少录制配置（profile.recording）")
    validate_profile(rec)
    return RecordedConfig(
        provider=str(account.get("provider") or ""),
        profile=rec,
        account=account,
    )


def client_factory(cfg: RecordedConfig, lg):
    """池客户端 = 伪桥接包回放 Transport（模型清单走手填，不自报）。"""
    return RecordedPseudoClient(RecordedTransport(cfg, lg), lg)


class RecordedPool(GenericClientPool):
    """录制式池。

    ``periodic_health_enabled=False``：回放的是真实对话发言，周期健康检查
    会烧站点额度并在账号里留下一堆「健康检查」发言——check_all（Task 4
    接守卫）跳过本池，只保留手动「检查凭证」。
    """

    periodic_health_enabled = False


def build_recorded_pool(store: Store, logger: Logger, prov: str) -> GenericClientPool:
    """给录制式 provider 建池。

    按 list_accounts 顺序取**首个带录制配置的账号**校验（Task 4 的分派
    保证「任一账号含 recording」才进来；若一律只看第一行，录制配置在第二
    个账号上时会误 raise）。一个带录制的账号都没有 → ValueError。
    """
    prov = str(prov or "").strip()
    accounts = store.list_accounts(prov) if prov else []
    for acc in accounts:
        if account_recording(acc) is not None:
            return RecordedPool(store, prov, logger, build_config, client_factory)
    raise ValueError(f"供应商 {prov} 没有任何带录制配置（profile.recording）的账号")
