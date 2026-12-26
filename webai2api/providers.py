"""多 provider 注册表：把 deepseek / chatglm 的账号池统一起来，按模型路由。"""
from __future__ import annotations

import json
from logging import Logger

from .adapters.base import AccountClient, GenericClientPool, account_enabled, account_ready
from .adapters.deepseek.pool import build_pool as build_deepseek_pool
from .adapters.chatglm.pool import build_pool as build_chatglm_pool
from .adapters.kimi.pool import build_pool as build_kimi_pool
from .adapters.qwen.pool import build_pool as build_qwen_pool
from .adapters.yuanbao.pool import build_web_pool as build_yuanbao_pool
from .adapters.openai_compat.pool import build_pool as build_compat_pool
from .store import Store
from . import models_config

DEFAULT_MODEL = "deepseek-v4.1-flash"

# 各 provider 的推荐额度 + 硬上限（面板可改，但不能超过上限）
# deepseek 网页会话实测约 128k（超限直接 400/空响应），保守标 128k。
# 智谱沿用既有平台级额度兜底；目录更新不等于新版型号的线上额度或选模验收。
DEFAULT_LIMITS: dict[str, dict[str, int]] = {
    "deepseek": {"context": 131_072, "output": 32_768},
    "chatglm": {"context": 1_048_576, "output": 131_072},
    "kimi": {"context": 262_144, "output": 32_768},
    "qwen": {"context": 262_144, "output": 65_536},
    "yuanbao": {"context": 131_072, "output": 32_768},
}
MAX_LIMITS: dict[str, dict[str, int]] = {
    "deepseek": {"context": 131_072, "output": 32_768},
    "chatglm": {"context": 1_048_576, "output": 131_072},
    "kimi": {"context": 1_000_000, "output": 65_536},
    "qwen": {"context": 1_000_000, "output": 65_536},
    "yuanbao": {"context": 1_000_000, "output": 65_536},
}

# 兼容旧导入的代码清单；运行目录以 models_config 的 canonical catalog 为准。
PROVIDER_MODELS: dict[str, list[str]] = {
    # 2026-12：DeepSeek 网页版只出 V4.1 Flash 一个模型。
    "deepseek": ["deepseek-v4.1-flash"],
    "chatglm": ["GLM-5.4", "GLM-5.3-Flash"],
    "kimi": ["kimi-k3", "kimi-k2.8", "kimi-k2.6"],
    "qwen": ["qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"],
    "yuanbao": ["hy4-flash", "hy4", "ds"],
}

# Backwards-compatible snapshot; runtime routing reads the canonical registry.
MODEL_PREFIXES: tuple[tuple[str, str], ...] = models_config.DEFAULT_PREFIXES

DEFAULT_PROVIDER = "deepseek"

# 对外可用的平台：DeepSeek / 智谱 / Kimi / 千问。
# Kimi 走网页版 Connect 协议；千问走每个账号一个隐藏 WebView2 中继（绕阿里风控）。
# 这些是「内置适配器」，需要专门代码；用户自定义的 OpenAI 兼容站点走
# openai_compat 通用池，不在这里。
STATIC_PROVIDERS: tuple[str, ...] = (
    "deepseek", "chatglm", "kimi", "qwen", "yuanbao",
)
PUBLIC_PROVIDERS: tuple[str, ...] = STATIC_PROVIDERS

# 平台元数据：面板供应商卡片显示名 + 官网（自定义站点没有，用 base_url）
PROVIDER_META: dict[str, tuple[str, str]] = {
    "deepseek": ("DeepSeek", "https://chat.deepseek.com"),
    "chatglm": ("智谱清言", "https://chatglm.cn"),
    "kimi": ("Kimi", "https://www.kimi.com"),
    "qwen": ("通义千问", "https://chat.qwen.ai"),
    "yuanbao": ("腾讯元宝", "https://yuanbao.tencent.com"),
}

# 平台级启停开关的设置键：值为 JSON 数组（被停用的 provider 名单），
# 存 KV settings 表，改开关即时生效、无需重启。
PROVIDER_DISABLED_KEY = "provider_disabled"


class ProviderDisabledError(RuntimeError):
    """平台被面板供应商开关停用（pick() 内部吞掉转 None，网关给友好 503）。"""

    def __init__(self, provider: str) -> None:
        super().__init__(f"provider {provider} is disabled")
        self.provider = provider


def provider_disabled_set(store) -> set[str]:
    """读 provider_disabled 设置（JSON 数组）；任何异常按空集处理。"""
    try:
        raw = json.loads(store.get_setting(PROVIDER_DISABLED_KEY, "[]") or "[]")
    except Exception:  # noqa: BLE001
        return set()
    if not isinstance(raw, list):
        return set()
    return {str(x).strip() for x in raw if str(x).strip()}


def set_provider_enabled(store, provider: str, enabled: bool) -> None:
    """启用/停用平台：从 provider_disabled 名单去掉/加入，排序后写回。"""
    prov = str(provider or "").strip()
    if not prov:
        return
    cur = provider_disabled_set(store)
    if enabled:
        cur.discard(prov)
    else:
        cur.add(prov)
    store.set_setting(
        PROVIDER_DISABLED_KEY, json.dumps(sorted(cur), ensure_ascii=False)
    )


# 自定义站点工具协议的设置键：值为 JSON 对象 {provider: proto}，
# 存 KV settings 表。三态：auto（原生优先+文本兜底，现状）/ pseudo
# （强制伪桥接：不给上游发 tools，协议注 system、回复文本解析）/ native
# （纯透传）。内置四家没有这个概念（它们各有自己的工具链路）。
COMPAT_TOOL_PROTO_KEY = "compat_tool_proto"

# 合法取值（读侧回退与写侧校验共用一份）
COMPAT_TOOL_PROTOS = ("auto", "pseudo", "native")


def compat_tool_proto(store, prov: str) -> str:
    """自定义站点工具协议：auto（默认）/ pseudo（强制伪桥接）/ native（纯透传）。

    任何异常/脏数据/非法值都回 auto——工具协议读错顶多走错链路，
    绝不能把聊天请求打挂；内置平台按约定返回 auto（调用方不应使用）。
    """
    prov = str(prov or "").strip()
    if not prov or prov in STATIC_PROVIDERS:
        return "auto"
    try:
        raw = json.loads(store.get_setting(COMPAT_TOOL_PROTO_KEY, "{}") or "{}")
    except Exception:  # noqa: BLE001
        return "auto"
    if not isinstance(raw, dict):
        return "auto"
    val = str(raw.get(prov) or "").strip().lower()
    return val if val in COMPAT_TOOL_PROTOS else "auto"


def set_compat_tool_proto(store, prov: str, proto: str) -> str:
    """写回协议；非法值抛 ValueError（调用方在端点里转 4xx 语义）。"""
    prov = str(prov or "").strip()
    val = str(proto or "").strip().lower()
    if not prov:
        raise ValueError("provider 不能为空")
    if prov in STATIC_PROVIDERS:
        raise ValueError("内置平台不支持切换工具协议")
    if val not in COMPAT_TOOL_PROTOS:
        raise ValueError(f"tool_proto 必须是 {'/'.join(COMPAT_TOOL_PROTOS)} 之一")
    try:
        raw = json.loads(store.get_setting(COMPAT_TOOL_PROTO_KEY, "{}") or "{}")
    except Exception:  # noqa: BLE001
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    raw[prov] = val
    store.set_setting(COMPAT_TOOL_PROTO_KEY, json.dumps(raw, ensure_ascii=False))
    return val


def infer_provider(model: str | None) -> str:
    m = (model or "").strip().lower()
    # 运行时读外置配置（支持面板自定义前缀/新平台），失败回退代码内表。
    try:
        return models_config.provider_for(m)
    except Exception:  # noqa: BLE001
        for prefix, prov in MODEL_PREFIXES:
            if m.startswith(prefix):
                return prov
        return DEFAULT_PROVIDER


def model_capabilities(model: str | None) -> dict:
    """Return the model's catalog-declared capabilities (no provider allowlist)."""
    record = models_config.model_entry(model)
    caps = record.get("capabilities")
    if isinstance(caps, dict):
        return json.loads(json.dumps(caps, ensure_ascii=False))
    # Unregistered/pass-through models receive the conservative generic shape;
    # known models always use their per-model catalog entry.
    return {
        "input": ["text"],
        "output": ["text"],
        "reasoning": {"supported": True},
    }


def model_limits(model: str | None) -> dict:
    """Resolve per-model limits, then platform defaults; outward limits are ints."""
    provider = infer_provider(model)
    fallback = DEFAULT_LIMITS.get(provider, DEFAULT_LIMITS["deepseek"])
    record = models_config.model_entry(model)
    limits = record.get("limits") if isinstance(record.get("limits"), dict) else {}
    resolved: dict[str, int] = {}
    unresolved = False
    for key in ("context", "output"):
        value = limits.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            resolved[key] = value
        else:
            resolved[key] = int(fallback[key])
            unresolved = True
    if unresolved:
        resolved["limit_source"] = str(record.get("limits_source") or "platform_default")
        resolved["limit_unverified"] = True
    return resolved


def is_unknown_model(model: str | None) -> bool:
    """Predicate for the gateway's future 400 unknown_model boundary."""
    return models_config.is_unknown_model(model)


def _all_provider_models() -> dict[str, list[str]]:
    """Runtime catalog from the canonical v2 registry only."""
    try:
        return models_config.all_models()
    except Exception:  # noqa: BLE001
        return {provider: list(ids) for provider, ids in PROVIDER_MODELS.items()}


# 兼容旧引用；快照由 canonical catalog 初始化，动态消费者应使用 model_catalog。
MODELS = [
    {"id": mid, "object": "model", "owned_by": f"{prov}-web"}
    for prov, ids in _all_provider_models().items()
    for mid in ids
]


class ProviderRegistry:
    def __init__(self, store: Store, logger: Logger) -> None:
        self.store = store
        self.logger = logger
        self._auth_fails: dict[str, int] = {}
        self.deepseek = build_deepseek_pool(store, logger)
        self.chatglm = build_chatglm_pool(store, logger)
        self.kimi = build_kimi_pool(store, logger)
        self.qwen = build_qwen_pool(store, logger)
        self.yuanbao = build_yuanbao_pool(store, logger)
        self._pools: dict[str, GenericClientPool] = {
            "deepseek": self.deepseek,
            "chatglm": self.chatglm,
            "kimi": self.kimi,
            "qwen": self.qwen,
            "yuanbao": self.yuanbao,
        }
        # 自定义站点：库里出现过、但不在内置表里的 provider，按需建通用池
        for prov in self._db_providers():
            if prov not in self._pools:
                self._ensure_pool(prov)

    def _db_providers(self) -> list[str]:
        try:
            return list(self.store.list_providers())
        except Exception:  # noqa: BLE001
            return []

    def _ensure_pool(self, provider: str) -> GenericClientPool | None:
        """给自定义站点建池（内置平台由构造时建好，不走这里）。

        分派（录制式接入，Task 4）：该 provider **任一账号**的 profile 列含
        ``recording`` 键 → 建 RecordedPool 回放池，否则走 openai_compat
        通用池——无 recording 键的账号行为逐点不变。判断每次按**现账号**
        重跑、不把分派结果缓存死：录制配置是「创建录制站」端点后来才写进
        账号列的（inspect/create 流程），ensure_pool 必须能感知这种晚写入
        （含普通池已缓存后再写录制配置的换建）。
        """
        prov = str(provider or "").strip()
        if not prov:
            return None
        if prov in STATIC_PROVIDERS:
            return self._pools.get(prov)
        # 函数内延迟导入防循环：adapters.recorded 是与 openai_compat 平级的
        # 可选适配器，顶层 import 会在包初始化时炸循环（同 build_config 取法）
        from .adapters.recorded.pool import (
            RecordedPool,
            account_recording,
            build_recorded_pool,
        )

        try:
            accounts = self.store.list_accounts(prov)
        except Exception:  # noqa: BLE001
            accounts = []
        want_recorded = any(account_recording(a) is not None for a in accounts)
        pool = self._pools.get(prov)
        if pool is not None:
            if isinstance(pool, RecordedPool) == want_recorded:
                return pool
            # 分派反转（录制配置后来才写入/被清掉）：换建对应类型的池
            self._pools.pop(prov, None)
        if want_recorded:
            try:
                pool = build_recorded_pool(self.store, self.logger, prov)
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("录制式站点 %s 建池失败: %s", prov, exc)
                return None
        else:
            try:
                pool = build_compat_pool(self.store, self.logger, prov)
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("自定义站点 %s 建池失败: %s", prov, exc)
                return None
        self._pools[prov] = pool
        return pool

    def ensure_pool(self, provider: str) -> None:
        """面板新建自定义站点后调用（公开入口）。"""
        self._ensure_pool(provider)

    def available_providers(self) -> list[str]:
        """当前已建池的平台（内置四家 + 已接入的自定义站点）。"""
        return sorted(self._pools)

    def is_disabled(self, prov: str) -> bool:
        """平台是否被面板供应商开关停用。"""
        return str(prov or "").strip() in provider_disabled_set(self.store)

    def disabled_providers(self) -> list[str]:
        """被停用的平台名单（排序后，供 /state 与网关判定）。"""
        return sorted(provider_disabled_set(self.store))

    def registration_catalog(self, allowed: set[str]) -> list[dict]:
        """Magpie 的会话注册表。只读本地目录，账号暂时过期不注销模型。"""
        if models_config.load().get("catalog_empty"):
            return []
        disabled = provider_disabled_set(self.store)
        ready, expired = set(), set()
        for account in self.store.list_accounts():
            provider = account["provider"]
            if (provider not in STATIC_PROVIDERS or provider in disabled
                    or (allowed and account["id"] not in allowed)):
                continue
            # 自动停用会同时写入 enabled=0 与 expired。普通停用、登录
            # 占位行及删除的账号不为注册表提供模型。
            if account.get("health") == "expired":
                expired.add(provider)
            elif account_enabled(account) and account_ready(account):
                ready.add(provider)

        out = []
        for provider, names in models_config.all_models().items():
            if provider not in ready and provider not in expired:
                continue
            for mid in names:
                entry = self._model_entry(mid, provider)
                if provider not in ready:
                    entry["tag"] = "需重新登录"
                out.append(entry)
        return out

    def model_catalog(self) -> list[dict]:
        """动态模型清单：默认清单 ∪ 账号配置里出现过的模型。

        以后新增模型只需在账号/设置里配置，无需改代码。
        停用平台（面板供应商开关）的模型不再对外展示。
        """
        seen: set[str] = set()
        out: list[dict] = []
        try:
            if bool(models_config.load().get("catalog_empty")):
                return []
        except Exception:  # noqa: BLE001
            pass
        # 1) 默认清单，但有可用账号的 provider 才展示（含自定义站点）；
        #    被停用的平台即使还有账号也不展示。
        #    与选号同口径，明确过期、停用、密钥失效的记录不算可用。
        active = {
            p for p in self._pools
            if any(account_enabled(a) and account_ready(a) for a in self.store.list_accounts(p))
            and not self.is_disabled(p)
        }
        active = active or {p for p in self._pools if not self.is_disabled(p)}
        for prov in active:
            for mid in _all_provider_models().get(prov, []):
                if mid not in seen:
                    seen.add(mid)
                    out.append(self._model_entry(mid, prov))
        # 2) 用量里实际出现过的模型（说明真的在用）；停用平台的残留也跳过，
        #    账号已删/已过期的平台同样跳过（用量历史不是「现在还能用」）。
        try:
            for row in self.store.list_used_models(limit=100):
                mid = models_config.resolve_model(str(row.get("model") or "").strip())
                record = models_config.load().get("models", {}).get(mid)
                # History is not a model registration. Compatibility-only names
                # remain accepted on requests, not re-advertised after use.
                if not isinstance(record, dict) or not record.get("provider"):
                    continue
                if mid and mid not in seen:
                    prov = infer_provider(mid)
                    if self.is_disabled(prov) or prov not in active:
                        continue
                    seen.add(mid)
                    out.append(self._model_entry(mid, prov))
        except Exception:
            pass
        # v2 models 是完整目录；显式空目录必须保留为空，不能被旧静态快照复活。
        return out

    @staticmethod
    def _model_entry(mid: str, prov: str) -> dict:
        # The external model record is authoritative for ownership and capability.
        record = models_config.model_entry(mid)
        actual_provider = str(record.get("provider") or prov)
        entry = {
            "id": mid,
            "object": "model",
            "owned_by": f"{actual_provider}-web",
            "capabilities": model_capabilities(mid),
            "limit": model_limits(mid),
        }
        meta = models_config.model_meta(mid)
        for key in ("variants", "tag", "free", "rate"):
            if key in meta:
                entry[key] = meta[key]
        model_quality = models_config.quality(mid)
        if model_quality:
            entry["quality"] = model_quality
        policy = models_config.fallback_policy(actual_provider)
        chain = models_config.fallback_chain(mid)
        if policy.get("enabled") and chain:
            entry["fallback"] = chain
        display = str(record.get("display") or "").strip()
        if display and display != mid:
            entry["name"] = display
        discovery = record.get("discovery")
        if isinstance(discovery, dict):
            entry["discovery"] = {
                "source": str(discovery.get("source") or ""),
                "status": str(discovery.get("status") or ""),
            }
        return entry

    def pool_for_model(self, model: str | None) -> GenericClientPool:
        m = (model or "").strip().lower()
        # 24 位以上纯小写字母数字 = 智谱智能体 ID（同样受平台开关约束）
        if len(m) >= 24 and m.isalnum() and models_config.is_unknown_model(model):
            if self.is_disabled("chatglm"):
                raise ProviderDisabledError("chatglm")
            return self.chatglm
        prov = infer_provider(model)
        if self.is_disabled(prov):
            raise ProviderDisabledError(prov)
        pool = self._pools.get(prov) or self._ensure_pool(prov)
        return pool or self.deepseek

    def pick(self, model: str | None, exclude: set[str] | None = None,
             allowed: set[str] | None = None,
             prefer: str | None = None) -> AccountClient | None:
        # 平台停用按「没有可用账号」处理：网关首轮选号与两处换号重试
        # 都走既有 None 分支，无需特判（显式点名账号的 pick_by_id 不受限）。
        try:
            return self.pool_for_model(model).pick(
                exclude, allowed=allowed, prefer=prefer
            )
        except ProviderDisabledError:
            return None

    def cooldowns(self) -> dict[str, int]:
        """各账号剩余冷却秒数（跨 provider 合并）。"""
        out: dict[str, int] = {}
        for pool in self._pools.values():
            try:
                out.update(pool.cooldowns())
            except Exception:  # noqa: BLE001
                pass
        return out

    def note_auth_failure(self, account_id: str) -> bool:
        """连续两次鉴权失败 → 自动停用账号，避免继续浪费请求。"""
        fails = self._auth_fails.get(account_id, 0) + 1
        self._auth_fails[account_id] = fails
        if fails >= 2:
            try:
                row = self.store.get_account_metadata(account_id)
                if not row:
                    return False
                self.store.update_account(account_id, enabled=0, health="expired")
            except Exception:
                self.logger.warning("账号 %s 无法更新登录状态", account_id)
                return False
            self._auth_fails.pop(account_id, None)
            self.logger.warning("账号 %s 连续鉴权失败，已自动停用", account_id)
            # 只让对应平台在下次选择时同步，保留其他账号冷却及正在处理的对话。
            self.invalidate_accounts(row["provider"])
            return True
        return False

    def note_auth_ok(self, account_id: str) -> None:
        self._auth_fails.pop(account_id, None)

    def pick_by_id(self, account_id: str) -> AccountClient | None:
        for pool in self._pools.values():
            ac = pool.pick_by_id(account_id)
            if ac:
                return ac
        return None

    def invalidate_accounts(self, provider: str) -> None:
        """在下次常规选号时同步该平台，保留在用客户端和冷却状态。"""
        pool = self._pools.get(provider)
        if pool is not None:
            pool.invalidate_accounts()

    def refresh(self, provider: str | None = None) -> None:
        """刷新账号池。指定 provider 时只重建该平台的池（增删账号只需一个）。"""
        if provider and provider not in self._pools:
            self._ensure_pool(provider)
        pools = ([self._pools[provider]] if provider in self._pools
                 else self._pools.values())
        for pool in pools:
            try:
                pool.refresh()
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("刷新账号池失败: %s", exc)

    def available(self) -> list[AccountClient]:
        out: list[AccountClient] = []
        for pool in self._pools.values():
            out.extend(pool.available())
        return out

    def all_accounts(self) -> list[AccountClient]:
        """跨 provider 汇总所有账号客户端（不过滤健康/冷却，供后台清理线程用）。"""
        out: list[AccountClient] = []
        for pool in self._pools.values():
            try:
                out.extend(pool.available())
            except Exception:  # noqa: BLE001
                pass
        return out
