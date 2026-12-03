"""多 provider 注册表：把 deepseek / chatglm 的账号池统一起来，按模型路由。"""
from __future__ import annotations

import json
from logging import Logger

from .adapters.base import AccountClient, GenericClientPool, account_ready
from .adapters.deepseek.pool import build_pool as build_deepseek_pool
from .adapters.chatglm.pool import build_pool as build_chatglm_pool
from .adapters.kimi.pool import build_pool as build_kimi_pool
from .adapters.qwen.pool import build_pool as build_qwen_pool
from .adapters.cantrust.pool import build_pool as build_cantrust_pool
from .adapters.openai_compat.pool import build_pool as build_compat_pool
from .store import Store
from . import models_config

DEFAULT_MODEL = "deepseek-v4.1-flash"

# 各 provider 的推荐额度 + 硬上限（面板可改，但不能超过上限）
# deepseek 网页会话实测约 128k（超限直接 400/空响应），保守标 128k。
# GLM-5.3 官方规格就是 1M 上下文 / 128K 输出（智谱开放平台、Z.AI、阿里云百炼、
# AWS Bedrock 模型卡一致），智谱清言网页版走同一模型，照实标 1M，别替它缩水。
DEFAULT_LIMITS: dict[str, dict[str, int]] = {
    "deepseek": {"context": 131_072, "output": 32_768},
    "chatglm": {"context": 1_048_576, "output": 131_072},
    "kimi": {"context": 262_144, "output": 32_768},
    "qwen": {"context": 262_144, "output": 65_536},
    "cantrust": {"context": 1_000_000, "output": 128_000},
}
MAX_LIMITS: dict[str, dict[str, int]] = {
    "deepseek": {"context": 131_072, "output": 32_768},
    "chatglm": {"context": 1_048_576, "output": 131_072},
    "kimi": {"context": 1_000_000, "output": 65_536},
    "qwen": {"context": 1_000_000, "output": 65_536},
    "cantrust": {"context": 1_000_000, "output": 128_000},
}

# 每个 provider 的默认模型清单（账号侧没配置时的兜底）。
# 注意：这里是「代码内兜底」，运行时以 data/models.json 为准（改模型不重打包）。
# qwen3.8-max 在网页反代下稳定性差（实测语序混乱/逻辑不连贯），生产建议 qwen3.7-plus。
PROVIDER_MODELS: dict[str, list[str]] = {
    # 2026-12：DeepSeek 网页版只出 V4.1 Flash 一个模型。
    "deepseek": ["deepseek-v4.1-flash"],
    "chatglm": ["GLM-5.3", "GLM-5.3-Flash"],
    "kimi": ["kimi-k3", "kimi-k2.8", "kimi-k2.6"],
    "qwen": ["qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"],
    "cantrust": [
        "ct-deepseek-v4.1-flash", "ct-glm-5.3-flash", "ct-claude-haiku-5.5",
        "ct-gpt-6-luna", "ct-mimo-v2.6-flash", "ct-hy3",
    ],
}

# 模型名前缀 → provider（代码内兜底；运行时以 data/models.json 的 prefixes 为准）。
MODEL_PREFIXES: tuple[tuple[str, str], ...] = (
    ("ct-", "cantrust"),
    ("glm", "chatglm"),
    ("kimi", "kimi"),
    ("moonshot", "kimi"),
    ("qwen", "qwen"),
    ("deepseek", "deepseek"),
)

DEFAULT_PROVIDER = "deepseek"

# 对外可用的平台：DeepSeek / 智谱 / Kimi / 千问 / CanTrustAI。
# Kimi 走网页版 Connect 协议；千问走每个账号一个隐藏 WebView2 中继（绕阿里风控）。
# 这些是「内置适配器」，需要专门代码；用户自定义的 OpenAI 兼容站点走
# openai_compat 通用池，不在这里。
STATIC_PROVIDERS: tuple[str, ...] = (
    "deepseek", "chatglm", "kimi", "qwen", "cantrust",
)
PUBLIC_PROVIDERS: tuple[str, ...] = STATIC_PROVIDERS

# 平台元数据：面板供应商卡片显示名 + 官网（自定义站点没有，用 base_url）
PROVIDER_META: dict[str, tuple[str, str]] = {
    "deepseek": ("DeepSeek", "https://chat.deepseek.com"),
    "chatglm": ("智谱清言", "https://chatglm.cn"),
    "kimi": ("Kimi", "https://www.kimi.com"),
    "qwen": ("通义千问", "https://chat.qwen.ai"),
    "cantrust": ("CanTrustAI", "https://www.cantrustai.xyz"),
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
# （纯透传）。内置五家没有这个概念（它们各有自己的工具链路）。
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
    """模型真实能力声明（/v1/models 元数据与 opencode 配置生成器共用一份）。

    能力只描述「网关真支持」：图片上行仅 deepseek/chatglm 有上传链路
    （kimi/qwen 未实现，声明了客户端就会真的发图、图片被静默丢弃——
    1.18 事故）；除明确的非思考模型外都按可输出思考处理。
    """
    mid = (model or "").strip().lower()
    prov = infer_provider(model)
    no_reasoning = mid in ("deepseek-chat", "deepseek-v4-flash")
    vision = prov in ("deepseek", "chatglm")
    return {
        "input": ["image", "text"] if vision else ["text"],
        "output": ["text"],
        "reasoning": {"supported": not no_reasoning},
    }


def model_limits(model: str | None) -> dict:
    return dict(DEFAULT_LIMITS.get(infer_provider(model), DEFAULT_LIMITS["deepseek"]))

def _all_provider_models() -> dict[str, list[str]]:
    """运行时清单：外置配置 ∪ 代码兜底（配置缺某平台时用代码清单补上）。"""
    out: dict[str, list[str]] = {}
    try:
        out = {k: list(v) for k, v in models_config.all_models().items()}
    except Exception:  # noqa: BLE001
        pass
    for prov, ids in PROVIDER_MODELS.items():
        cur = out.setdefault(prov, [])
        for mid in ids:
            if mid not in cur:
                cur.append(mid)
    return out


# 兼容旧引用（静态快照；动态清单请用 ProviderRegistry.model_catalog）
MODELS = [
    {"id": mid, "object": "model", "owned_by": f"{prov}-web"}
    for prov, ids in PROVIDER_MODELS.items()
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
        self.cantrust = build_cantrust_pool(store, logger)
        self._pools: dict[str, GenericClientPool] = {
            "deepseek": self.deepseek,
            "chatglm": self.chatglm,
            "kimi": self.kimi,
            "qwen": self.qwen,
            "cantrust": self.cantrust,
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
        """当前已建池的平台（内置五家 + 已接入的自定义站点）。"""
        return sorted(self._pools)

    def is_disabled(self, prov: str) -> bool:
        """平台是否被面板供应商开关停用。"""
        return str(prov or "").strip() in provider_disabled_set(self.store)

    def disabled_providers(self) -> list[str]:
        """被停用的平台名单（排序后，供 /state 与网关判定）。"""
        return sorted(provider_disabled_set(self.store))

    def model_catalog(self) -> list[dict]:
        """动态模型清单：默认清单 ∪ 账号配置里出现过的模型。

        以后新增模型只需在账号/设置里配置，无需改代码。
        停用平台（面板供应商开关）的模型不再对外展示。
        """
        seen: set[str] = set()
        out: list[dict] = []
        # 1) 默认清单，但有可用账号的 provider 才展示（含自定义站点）；
        #    被停用的平台即使还有账号也不展示。
        #    「可用」与选号同口径：enabled=0（停用/连续鉴权失败自动停用）和
        #    health=expired（凭证过期）的账号不算——否则 UI 会亮出一批
        #    选了也只会报错的模型。
        def usable(account: dict) -> bool:
            return (
                account_ready(account)
                and int(account.get("enabled", 1) or 0) != 0
                and (account.get("health") or "ok") != "expired"
            )

        active = {
            p for p in self._pools
            if any(usable(a) for a in self.store.list_accounts(p))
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
                mid = (row.get("model") or "").strip()
                if len(mid) >= 3 and mid not in seen:
                    prov = infer_provider(mid)
                    if self.is_disabled(prov) or prov not in active:
                        continue
                    seen.add(mid)
                    out.append(self._model_entry(mid, prov))
        except Exception:
            pass
        # 全部平台被停用时宁可返回空清单，也不落回静态 MODELS（那会把
        # 停用平台也亮出去）；没人动开关时保持原兜底。
        return out or (MODELS if not self.disabled_providers() else [])

    @staticmethod
    def _model_entry(mid: str, prov: str) -> dict:
        # 附带真实能力/额度元数据：客户端可据此自动配置，不再依赖
        # 静态写死（OpenAI schema 之外的字段客户端会忽略，加字段安全）
        entry = {
            "id": mid,
            "object": "model",
            "owned_by": f"{prov}-web",
            "capabilities": model_capabilities(mid),
            "limit": model_limits(mid),
        }
        # 档位/标签等外置元数据（data/models.json 的 meta），新增模型无需改代码。
        meta = models_config.model_meta(mid)
        for key in ("variants", "tag", "free", "rate"):
            if key in meta:
                entry[key] = meta[key]
        return entry

    def pool_for_model(self, model: str | None) -> GenericClientPool:
        m = (model or "").strip().lower()
        # 24 位以上纯小写字母数字 = 智谱智能体 ID（同样受平台开关约束）
        if len(m) >= 24 and m.isalnum():
            if self.is_disabled("chatglm"):
                raise ProviderDisabledError("chatglm")
            return self.chatglm
        prov = infer_provider(m)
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
                self.store.update_account(account_id, enabled=0, health="expired")
            except Exception:
                pass
            self.logger.warning("账号 %s 连续鉴权失败，已自动停用", account_id)
            self.refresh()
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
