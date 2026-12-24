"""上游模型发现器。

网页逆向项目的上游模型接口不公开且经常改版，硬抓上游接口既脆弱又容易
触发风控。所以发现源按可靠性分三层，逐层兜底：

1. **站点自报**（``register_transport`` 挂进来的探测函数）——最准，由各站点
   决定怎么问（自己的接口 / 代码里的候选表 / 干脆不报）；
2. **本机真实用量**（``usage_log`` 里出现过的 model，说明真的请求过）；
3. **账号声明与代码候选表**。

新站点只要在接入时调一次 ``register_transport(provider, list_models)``，
框架就自动把它纳入发现流程，并顺手补齐 ``prefixes`` / ``fallbacks``
（漏登记会让模型名路由回退到 deepseek，是接入新站最容易踩的坑）。
"""
from __future__ import annotations

import logging
from typing import Callable

from . import models_config

log = logging.getLogger("webai2api.model_discovery")

_store_ref: object | None = None
_registry_ref: object | None = None

# 站点自报的模型探测：provider → () -> list[str]
_TRANSPORT_PROBES: dict[str, Callable[[], list[str]]] = {}

# 各家的代码候选表 / 账号常数（仅 deepseek、kimi 有）
_EXTRA_SOURCES: dict[str, Callable[[], list[str]]] = {}


def bind_store(store: object) -> None:
    """由 build_app 注入 Store 实例（避免发现器去全局模块里找）。"""
    global _store_ref
    _store_ref = store


def bind_registry(registry: object) -> None:
    """由 build_app 注入 ProviderRegistry 实例（供结构化探测复用现有客户端）。"""
    global _registry_ref
    _registry_ref = registry


def _store() -> object | None:
    return _store_ref


def _registry() -> object | None:
    return _registry_ref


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
            mid = str(m).strip()
            if mid and mid not in seen:
                seen.add(mid)
                out.append(mid)
    return out


def _deepseek_extras() -> list[str]:
    from .adapters.deepseek.config import EXPOSED_MODELS

    return [m for m in EXPOSED_MODELS if m != "default"]


def _kimi_extras() -> list[str]:
    from .adapters.kimi.client import _MODEL_CANDIDATES

    return list(_MODEL_CANDIDATES)


_EXTRA_SOURCES.update({"deepseek": _deepseek_extras, "kimi": _kimi_extras})


def discover(provider: str) -> list[str]:
    """单个平台的完整发现：站点自报 → 结构化探测 → 本机用量 → 账号 → 代码候选表。"""
    extra: list[str] = []
    probe = _TRANSPORT_PROBES.get(provider)
    if probe is not None:
        try:
            extra.extend(str(x) for x in (probe() or []))
        except Exception as exc:  # noqa: BLE001
            log.warning("站点模型探测失败 %s: %s", provider, exc)
    if _registry_ref is not None:
        try:
            from . import catalog_sync

            res = catalog_sync.sync(
                _store(), _registry_ref, provider=provider, force=False, include_remote_rules=False
            )
            prov_info = (res.get("providers") or {}).get(provider) or {}
            extra.extend(str(x) for x in (prov_info.get("added") or []))
            extra.extend(str(x) for x in (prov_info.get("updated") or []))
        except Exception as exc:  # noqa: BLE001
            log.debug("结构化模型探测跳过 %s: %s", provider, exc)
    src = _EXTRA_SOURCES.get(provider)
    if src is not None:
        try:
            extra.extend(src())
        except Exception:  # noqa: BLE001
            pass

    found = _discover(provider, extra)
    if found:
        # 发现结果顺手补齐 prefixes / fallbacks：新站点漏登记时模型名会被
        # 路由回退到 deepseek，表现为「请求打到别的平台」，极难查
        try:
            models_config.register_provider(provider, found)
        except Exception as exc:  # noqa: BLE001
            log.debug("登记 %s 模型清单失败: %s", provider, exc)
    return found


def register_transport(provider: str, list_models: Callable[[], list[str]]) -> None:
    """新站点接入时调用：挂上模型探测，并立即补齐 provider 登记。

    探测函数应自己吞掉网络异常；框架这边也会兜（失败只降级为「没有自报
    模型」，不影响账号与工具链路）。
    """
    prov = str(provider or "").strip()
    if not prov:
        return
    _TRANSPORT_PROBES[prov] = list_models
    models_config.register_provider(prov)
    models_config.register_discoverer(prov, lambda: discover(prov))


def register_all() -> None:
    """把内置平台的发现器注册进 models_config（应用启动时调一次）。"""
    providers = set(_EXTRA_SOURCES) | set(_TRANSPORT_PROBES)
    providers.update(("deepseek", "chatglm", "kimi", "qwen", "yuanbao"))
    for prov in sorted(providers):
        models_config.register_discoverer(prov, lambda p=prov: discover(p))


# ── 兼容旧引用 ──
def discover_deepseek() -> list[str]:
    return discover("deepseek")


def discover_chatglm() -> list[str]:
    return discover("chatglm")


def discover_kimi() -> list[str]:
    return discover("kimi")


def discover_qwen() -> list[str]:
    return discover("qwen")
