"""上游模型发现器（安全版）。

网页逆向项目的上游模型接口不公开且经常改版，硬去抓上游接口既脆弱又容易
触发风控。这里的发现器只聚合**本机已经出现过的真实模型**：
- 用量记录里出现过的 model（说明真的请求过）
- 账号配置里声明过的 models
- 各 adapter 代码里已知的候选模型（kimi 候选表 / deepseek 暴露清单）

这些数据源可靠、无需登录、无网络风险。发现结果由 models_config.discover_all
与用户配置合并（不覆盖手改）。若将来要接真正的上游接口，只需 register 一个新
发现器即可，不影响主流程。
"""
from __future__ import annotations

import logging

log = logging.getLogger("webai2api.model_discovery")

_store_ref: object | None = None


def bind_store(store: object) -> None:
    """由 build_app 注入 Store 实例（避免发现器去全局模块里找）。"""
    global _store_ref
    _store_ref = store


def _store() -> object | None:
    return _store_ref


def _from_usage(provider: str) -> list[str]:
    store = _store()
    if store is None:
        return []
    try:
        from .providers import infer_provider

        out: list[str] = []
        for row in store.list_used_models(limit=200):
            mid = (row.get("model") or "").strip()
            if len(mid) >= 3 and infer_provider(mid) == provider:
                out.append(mid)
        return out
    except Exception as exc:  # noqa: BLE001
        log.debug("用量模型发现失败 %s: %s", provider, exc)
        return []


def _from_accounts(provider: str) -> list[str]:
    store = _store()
    if store is None:
        return []
    try:
        out: list[str] = []
        for acc in store.list_accounts(provider):
            for m in acc.get("models") or []:
                mid = str(m).strip()
                if len(mid) >= 3:
                    out.append(mid)
        return out
    except Exception as exc:  # noqa: BLE001
        log.debug("账号模型发现失败 %s: %s", provider, exc)
        return []


def _discover(provider: str, extra: list[str] | None = None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for src in (_from_usage(provider), _from_accounts(provider), extra or []):
        for m in src:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def discover_deepseek() -> list[str]:
    try:
        from .adapters.deepseek.config import EXPOSED_MODELS
        extra = [m for m in EXPOSED_MODELS if m != "default"]
    except Exception:  # noqa: BLE001
        extra = []
    return _discover("deepseek", extra)


def discover_chatglm() -> list[str]:
    return _discover("chatglm")


def discover_kimi() -> list[str]:
    try:
        from .adapters.kimi.client import _MODEL_CANDIDATES
        extra = list(_MODEL_CANDIDATES)
    except Exception:  # noqa: BLE001
        extra = []
    return _discover("kimi", extra)


def discover_qwen() -> list[str]:
    return _discover("qwen")


def register_all() -> None:
    """把发现器注册进 models_config（在应用启动时调用一次）。"""
    from . import models_config

    models_config.register_discoverer("deepseek", discover_deepseek)
    models_config.register_discoverer("chatglm", discover_chatglm)
    models_config.register_discoverer("kimi", discover_kimi)
    models_config.register_discoverer("qwen", discover_qwen)
