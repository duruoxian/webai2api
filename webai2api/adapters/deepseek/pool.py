"""多账号客户端池。

为每个"启用的账号"构造一份 DeepSeek 配置与客户端实例（各自独立凭证、
互不干扰），并提供"选一个可用账号"的轮询逻辑。

改进点：
- 客户端按账号缓存，只有账号信息变化时才重建（避免每请求查库/重建）
- 支持把某账号临时标记为"冷却中"（如凭证失效），自动跳到其他账号
- 创建客户端时不长时间持锁
"""

from __future__ import annotations

import json
import threading
import time
from logging import Logger

from ...store import Store
from ...paths import user_data_dir
from ..base import account_ready, AccountClient as BaseAccountClient, dispose_client
from . import config as ds_config
from .services.deepseek_client import DeepSeekWebClient

PROVIDER = "deepseek"
COOLDOWN_SECONDS = 120


def _truthy(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _is_rate_limited(exc: Exception) -> bool:
    low = str(exc).lower()
    return any(w in low for w in ("429", "rate limit", "too many", "限流", "频繁"))


# 封禁类熔断：7 天长冷却。对着已封账号重试/续写只会加重风控记录。
BAN_COOLDOWN_SECONDS = 7 * 24 * 3600


def _is_banned_exc(exc: Exception) -> bool:
    low = str(exc).lower()
    return any(
        w in low
        for w in (
            "封禁",
            "被封",
            "封号",
            "封停",
            "账号已被限制",
            "账号异常",
            "banned",
            "suspended",
        )
    )


def _base_defaults(store: Store) -> dict:
    """从 settings 读取全局默认（可被面板修改）。"""
    return {
        "base_url": store.get_setting("deepseek_base_url", "https://chat.deepseek.com"),
        "wasm_path": store.get_setting("deepseek_wasm_path", "./sha3_wasm_bg.wasm"),
        "default_model": store.get_setting("deepseek_default_model", "deepseek-v4.1-flash"),
        "anti_min": float(store.get_setting("deepseek_anti_min", "1.5")),
        "anti_max": float(store.get_setting("deepseek_anti_max", "3.0")),
        "max_concurrency": int(store.get_setting("deepseek_max_concurrency", "1")),
        "timeout": int(store.get_setting("deepseek_timeout", "180")),
        "session_cache": store.get_setting("deepseek_session_cache", "true"),
        "cache_ttl": int(store.get_setting("deepseek_cache_ttl", "43200")),
        "cache_max_size": int(store.get_setting("deepseek_cache_max_size", "2000")),
        "daily_limit": int(store.get_setting("deepseek_daily_limit", "150")),
        "long_pause_chance": float(
            store.get_setting("deepseek_long_pause_chance", "0.02")
        ),
        "max_turns": int(store.get_setting("deepseek_max_turns", "40")),
        "min_interval": float(
            store.get_setting("deepseek_min_request_interval", "1.2")
        ),
        "search": store.get_setting("deepseek_search", "true"),
    }


def _parse_profile(raw: object) -> dict:
    """账号 profile 可能是 JSON 字符串 / dict / 空，容错解析。"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _session_store_path(account: dict) -> str:
    """每账号一个会话持久化文件：<user_data>/deepseek_sessions/<id>.json。"""
    try:
        d = user_data_dir() / "deepseek_sessions"
        d.mkdir(parents=True, exist_ok=True)
        return str(d / f"{account['id']}.json")
    except OSError:
        return ""


def build_config(store: Store, account: dict) -> ds_config.AppConfig:
    """按账号 + 全局默认构造一份 AppConfig。"""
    d = _base_defaults(store)
    prof = _parse_profile(account.get("profile"))
    return ds_config.AppConfig(
        env_file_path=store.db_path.parent / ".env.virtual",
        env_file_created=False,
        host="127.0.0.1",
        port=0,
        api_prefix="/v1",
        log_level=store.get_setting("log_level", "INFO"),
        debug_dump_all=False,
        request_timeout=d["timeout"],
        server_api_keys=[],
        auth_token=account.get("auth_token", ""),
        device_id=account.get("device_id", ""),
        settings_token=account.get("settings_token", ""),
        cookie=account.get("cookie", ""),
        base_url=d["base_url"],
        wasm_path=d["wasm_path"],
        default_model=d["default_model"],
        delete_conversation=not _truthy(d["session_cache"]),
        max_concurrency=d["max_concurrency"],
        queue_wait_timeout=60,
        admin_password="",
        anti_rate_limit_enabled=True,
        anti_rate_limit_min_delay=d["anti_min"],
        anti_rate_limit_max_delay=d["anti_max"],
        user_agent=str(prof.get("ua") or ""),
        device_model=str(prof.get("platform") or ""),
        session_store_path=_session_store_path(account),
        daily_request_limit=d["daily_limit"],
        long_pause_chance=d["long_pause_chance"],
        max_turns_per_session=d["max_turns"],
        min_request_interval=d["min_interval"],
        proxy=str(account.get("proxy") or ""),
        egress=str(account.get("egress") or "system"),
        session_cache_enabled=_truthy(d["session_cache"]),
        session_cache_max_size=max(1, d["cache_max_size"]),
        session_cache_ttl=d["cache_ttl"],
        search_enabled=_truthy(d["search"]),
    )


def build_pool(store: Store, logger: Logger) -> "ClientPool":
    return ClientPool(store, logger)


class AccountClient(BaseAccountClient):
    """DeepSeek 版账号客户端：叠加封禁长冷却；日配额/风险指标持久化
    复用 adapters.base 的通用实现（acc_stats，跨重启保留、按自然日归零）。"""

    def mark_bad(
        self, seconds: int = COOLDOWN_SECONDS, exc: Exception | None = None
    ) -> None:
        if exc is not None and _is_banned_exc(exc):
            self.cooldown_until = time.time() + BAN_COOLDOWN_SECONDS
            return
        super().mark_bad(seconds=seconds, exc=exc)


class ClientPool:
    def __init__(self, store: Store, logger: Logger) -> None:
        self.store = store
        self.logger = logger
        self._lock = threading.Lock()
        self._clients: dict[str, AccountClient] = {}
        self._rr = 0
        self._last_sync = 0.0

    def _sync(self) -> None:
        """按数据库状态同步客户端池（调用方需持锁）。

        为避免每个请求都查库，非 refresh 情况下最多每 5 秒同步一次。
        """
        now = time.time()
        force = self._last_sync == 0.0
        if not force and now - self._last_sync < 5:
            return
        self._last_sync = now

        accounts = self.store.list_accounts(PROVIDER)
        want = {a["id"] for a in accounts if a.get("enabled")}
        for aid in list(self._clients.keys()):
            if aid not in want:
                # 停用/删除的账号同样走 dispose（W-DS-2）：只 pop 会让
                # keep-alive 连接/浏览器会话脱离释放路径而泄漏。
                old = self._clients.pop(aid, None)
                if old is not None:
                    try:
                        dispose_client(old.client)
                    except Exception as exc:  # noqa: BLE001
                        self.logger.warning("释放旧客户端失败（%s）: %s", aid, exc)
        for a in accounts:
            if not a.get("enabled"):
                continue
            cached = self._clients.get(a["id"])
            if (
                cached
                and cached.account.get("updated_at") == a.get("updated_at")
                and (cached.account.get("health") or "") == (a.get("health") or "")
                and (cached.account.get("auth_token") or "")
                == (a.get("auth_token") or "")
            ):
                # 三元比较（A7 / W-DS-1，对齐 adapters.base.GenericClientPool）：
                # 只比 updated_at 会漏掉同 tick 的 health 变更，以及
                # set_account_health 写轮换 token 不碰 updated_at 的情况。
                continue
            try:
                cfg = build_config(self.store, a)
                client = DeepSeekWebClient(config=cfg, logger=self.logger)
                old = self._clients.get(a["id"])
                ac = AccountClient(a, client, cfg, store=self.store)
                if old:
                    # 保留封禁长冷却与限流计数（重建不清冷却）
                    ac.cooldown_until = old.cooldown_until
                    ac.rate_hits = old.rate_hits
                    dispose_client(old.client)
                self._clients[a["id"]] = ac
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("账号 %s 初始化失败: %s", a.get("name"), exc)

    def refresh(self) -> None:
        with self._lock:
            # 先逐个释放旧客户端再清空（W-DS-2）：直接 clear() 会让
            # DeepSeek 的 keep-alive 连接/浏览器会话脱离 dispose 路径。
            for old in self._clients.values():
                try:
                    dispose_client(old.client)
                except Exception as exc:  # noqa: BLE001
                    self.logger.warning(
                        "释放旧客户端失败（%s）: %s",
                        old.account.get("name"),
                        exc,
                    )
            self._clients.clear()
            self._last_sync = 0.0
            self._sync()

    def available(self) -> list[AccountClient]:
        with self._lock:
            self._sync()
            return list(self._clients.values())

    def pick(
        self,
        exclude: set[str] | None = None,
        allowed: set[str] | None = None,
        prefer: str | None = None,
    ) -> AccountClient | None:
        """轮询选一个"健康"的可用账号，可排除 / 限定账号范围 / 优先指定。

        全部处于冷却时，只有冷却快结束（≤45 秒）才勉强放行。
        """
        exclude = exclude or set()
        with self._lock:
            self._sync()
            def enabled(c) -> bool:
                return int(c.account.get("enabled", 1) or 0) != 0

            items = [
                c
                for c in self._clients.values()
                if c.account["id"] not in exclude
                and c.healthy()
                and enabled(c)
                and (c.account.get("health") or "ok") != "expired"
                and account_ready(c.account)
                and not c.daily_exhausted()
            ]
            if not items:
                cooling = [
                    c
                    for c in self._clients.values()
                    if c.account["id"] not in exclude
                    and enabled(c)
                    and (c.account.get("health") or "ok") != "expired"
                    and account_ready(c.account)
                    and not c.daily_exhausted()
                ]
                items = [c for c in cooling if c.cooldown_left() <= 45]
            if allowed:
                items = [c for c in items if c.account["id"] in allowed]
            if not items:
                return None
            # 两级选号：health=error/expired 的账号不参与轮询、只作兜底
            # （与 base 池同款，见 base.py 注释）
            good = [
                c
                for c in items
                if (c.account.get("health") or "ok") not in ("error", "expired")
            ]
            if good:
                items = good
            if prefer:
                for c in items:
                    if c.account["id"] == prefer:
                        return c
            # 负载分散：优先选无在途请求的账号，避免新请求堆到同一账号
            # 队列里白等（最长 60s）而别的账号闲置；全忙时回退原轮询
            # （每账号队列本身已串行化，不会真并发打同一 cookie）。
            idle = [c for c in items if c.client.request_queue.pending() == 0]
            pool_items = idle or items
            self._rr = (self._rr + 1) % len(pool_items)
            return pool_items[self._rr]

    def cooldowns(self) -> dict[str, int]:
        """各账号剩余冷却秒数（>0 表示正在休息）。"""
        with self._lock:
            self._sync()
            return {
                aid: c.cooldown_left()
                for aid, c in self._clients.items()
                if c.cooldown_left() > 0
            }

    def pick_by_id(self, account_id: str) -> AccountClient | None:
        with self._lock:
            self._sync()
            return self._clients.get(account_id)
