"""通用多账号客户端池。

为每个"启用的账号"构造一份配置与客户端实例（各自独立凭证、互不干扰），
并提供"选一个可用账号"的轮询逻辑。具体 provider 通过传入的配置工厂与
客户端工厂定制，供 deepseek / chatglm 等复用。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from logging import Logger
from typing import Callable, Literal

from .. import credential_mode
from ..store import Store


ATTEMPT_BUDGET_TOTAL = 5


class AttemptBudget:
    """Request-wide attempt budget shared by the gateway and adapters."""

    def __init__(self, total: int = ATTEMPT_BUDGET_TOTAL) -> None:
        self.total = max(0, int(total))
        self.attempts = 0
        self.retry_reasons: list[str] = []
        self._lock = threading.Lock()

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self.total - self.attempts)

    def take(self, reason: str = "") -> bool:
        with self._lock:
            if self.attempts >= self.total:
                return False
            if self.attempts:
                self.retry_reasons.append(reason or "unknown_upstream")
            self.attempts += 1
            return True

    def update_usage(self, base: dict) -> None:
        with self._lock:
            base.update(
                attempts=self.attempts,
                retry_reasons=list(self.retry_reasons),
            )


class AttemptBudgetExhausted(RuntimeError):
    """Request-wide retry budget exhausted; not an account failure."""


AbortStatus = Literal[
    "stopped", "already_done", "unknown_request", "unsupported", "timeout", "error"
]


@dataclass(frozen=True, slots=True)
class AbortResult:
    """Frozen stop result shared by adapters and the gateway."""

    status: AbortStatus
    request_id: str
    mechanism: str = ""
    upstream_stopped: bool | None = None
    elapsed_ms: int = 0
    detail: str = ""

COOLDOWN_SECONDS = 300
# 限流冷却：首次 60s，连续命中翻倍，封顶 5 分钟。用户「没怎么用」却被锁
# 9~15 分钟，是旧 15 分钟封顶 + rate_hits 跨小时累计的结果（2026-12-03）。
RATE_COOLDOWN_FIRST = 60
RATE_COOLDOWN_CAP = 300
# 两次限流间隔超过这个时长，视为新的一轮：计数重置，冷却从 60s 重新开始。
RATE_DECAY_SECONDS = 600


def account_ready(account: dict) -> bool:
    """账号是否有一份可用登录态（薄包装 `credential_mode.account_ready`）。

    保持函数名与 6 处调用点不动：profile 模式（元宝 state-only）以
    「`browser_profiles/<acc_id>` 存在 + `profile.login.ok`」为判据，
    其它平台仍是 auth_token/cookie。
    """
    return credential_mode.account_ready(account)


# 租约 TTL：relay 单轮 600s + 40s 余量（设计书 §7.9）。正常路径显式释放，
# TTL 只作崩溃兜底。
LEASE_TTL_S = 640.0


class SessionBusyError(RuntimeError):
    """409 元数据；文本以 `session_busy` 开头（网关分类只认该子串）。"""

    def __init__(self, reason: str = "busy", *, same_conv: bool = False,
                 retry_after_ms: int = 1000) -> None:
        reason = reason if reason in ("busy", "conv_hold") else "busy"
        super().__init__(f"session_busy: {reason}")
        self.status_code = 409
        self.code = "session_busy"
        self.reason = reason
        self.same_conv = same_conv is True
        self.retry_after_ms = max(1, int(retry_after_ms))
        self.headers = {"Retry-After": "1"}
        self.payload = {
            "error": "session_busy", "code": "session_busy", "reason": reason,
            "same_conv": self.same_conv, "retry_after_ms": self.retry_after_ms,
        }


@dataclass
class Lease:
    """账号级在途租约（I1 强制点二）。`release()` 幂等。"""

    account_id: str
    conv_key: str = ""
    owner: str = ""
    expires_at: float = 0.0
    released: bool = False
    _on_release: Callable[[], None] | None = field(default=None, repr=False)

    def expired(self, now: float | None = None) -> bool:
        return self.released or (
            self.expires_at > 0 and (now or time.time()) >= self.expires_at
        )

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        callback = self._on_release
        self._on_release = None
        if callback is not None:
            callback()


def _is_rate_limited(exc: Exception) -> bool:
    low = str(exc).lower()
    return any(w in low for w in ("429", "rate limit", "too many", "限流", "频繁"))


class AccountClient:
    """一个账号 + 它的客户端。"""

    RISK_METRICS = (
        "sessions_created", "sessions_deleted", "cache_hit", "cache_miss",
        "upstream_requests", "rate_limit_hits",
    )

    def __init__(self, account: dict, client, config, store: Store | None = None) -> None:
        self.account = account
        self.client = client
        self.config = config
        self.store = store
        self.cooldown_until = 0.0
        # 最近一次该账号被冷却的失败类别（upstream_auth/rate_limited/...）；
        # 网关据此在“全部账号冷却”时区分「重新登录」与「限流等待」。
        self.last_failure_reason = ""
        self.rate_hits = 0
        self._rate_last = 0.0
        # ── 日请求配额：有 store 时持久化（跨重启累计、按自然日归零）──
        self.daily_limit = int(getattr(config, "daily_request_limit", 0) or 0)
        self._daily_day = time.strftime("%Y-%m-%d")
        self._daily_count = 0
        self._daily_base = self._load_daily()
        self._risk_last_read: dict | None = None
        self._risk_lock = threading.Lock()
        # 在途租约（单活跃槽平台的跨请求互斥；详见 Lease / all_busy）
        self._lease_lock = threading.Lock()
        self._lease: Lease | None = None

    def abort(self, request_id: str, *, timeout_s: float = 2.0) -> AbortResult:
        """Stop an in-flight request, delegating to the provider client when available."""
        fn = getattr(self.client, "abort", None)
        if callable(fn):
            try:
                result = fn(request_id, timeout_s=timeout_s)
            except TypeError:
                result = fn(request_id)
            if isinstance(result, AbortResult):
                return result
            if isinstance(result, dict):
                return AbortResult(
                    status=str(result.get("status") or "error"),  # type: ignore[arg-type]
                    request_id=str(result.get("request_id") or request_id),
                    mechanism=str(result.get("mechanism") or ""),
                    upstream_stopped=result.get("upstream_stopped"),
                    elapsed_ms=int(result.get("elapsed_ms") or 0),
                    detail=str(result.get("detail") or ""),
                )
        return AbortResult(
            status="unsupported",
            request_id=str(request_id or ""),
            mechanism="default",
        )

    def _account_id(self) -> str:
        return str(self.account.get("id") or "")

    @staticmethod
    def _today() -> str:
        return time.strftime("%Y-%m-%d")

    def _load_daily(self) -> int:
        if self.store is None or not self._account_id():
            return 0
        try:
            return int(self.store.get_stat(self._account_id(), self._daily_day, "requests"))
        except Exception:  # noqa: BLE001
            return 0

    def _roll_day(self) -> None:
        today = time.strftime("%Y-%m-%d")
        if today != self._daily_day:
            self._daily_day = today
            self._daily_count = 0
            self._daily_base = self._load_daily()

    def daily_used(self) -> int:
        """当日已用请求数：持久起点 + 本进程增量（读路径不落库，安全用于 pick() 热路径）。"""
        self._roll_day()
        if self.store is not None and self._account_id():
            return int(self._daily_base) + int(self._daily_count)
        return int(self._daily_count)

    def daily_exhausted(self) -> bool:
        """当日请求数已达上限则不可用（limit<=0 表示不限）。"""
        return self.daily_limit > 0 and self.daily_used() >= self.daily_limit

    # ── 在途租约 ──────────────────────────────────────
    def lease(self) -> Lease | None:
        with self._lease_lock:
            return self._lease if self._lease and not self._lease.expired() else None

    def lease_busy(self) -> bool:
        with self._lease_lock:
            lease = self._lease
            if lease is None:
                return False
            if lease.expired():
                self._lease = None
                return False
            return True

    def try_lease(self, conv_key: str = "", *, owner: str = "",
                  ttl: float = LEASE_TTL_S) -> Lease | None:
        """拿账号租约；已被别人持有返回 None（调用方立即 409，不排队）。"""
        with self._lease_lock:
            current = self._lease
            if current is not None and current.expired():
                self._lease = None
                current = None
            if current is not None and not (owner and current.owner == owner):
                return None
            # ttl<=0 取默认 LEASE_TTL_S；显式正数按给定值（测试可用短 TTL）
            span = float(ttl)
            if span <= 0:
                span = LEASE_TTL_S
            lease = Lease(
                account_id=self._account_id(),
                conv_key=str(conv_key or ""),
                owner=str(owner or ""),
                expires_at=time.time() + span,
            )
            lease._on_release = lambda: self._release_lease(lease)
            self._lease = lease
            return lease

    def _release_lease(self, lease: Lease) -> None:
        with self._lease_lock:
            if self._lease is lease:
                self._lease = None

    def healthy(self) -> bool:
        return self.cooldown_until < time.time()

    def cooldown_left(self) -> int:
        return max(0, int(self.cooldown_until - time.time()))

    def mark_bad(self, seconds: int = COOLDOWN_SECONDS, exc: Exception | None = None) -> None:
        # 限流：首次 60 秒，连续命中逐步翻倍，封顶 5 分钟；隔 10 分钟
        # 没再撞就重新计数（否则偶尔几次限流会把冷却越叠越长）。
        if exc is not None and _is_rate_limited(exc):
            now = time.time()
            if self._rate_last and now - self._rate_last > RATE_DECAY_SECONDS:
                self.rate_hits = 0
            self._rate_last = now
            self.rate_hits += 1
            seconds = min(
                RATE_COOLDOWN_CAP,
                RATE_COOLDOWN_FIRST * (2 ** (self.rate_hits - 1)),
            )
        self.cooldown_until = time.time() + seconds

    def mark_ok(self) -> None:
        self.cooldown_until = 0.0
        self.last_failure_reason = ""
        self.rate_hits = 0
        self._rate_last = 0.0
        self._roll_day()
        self._daily_count += 1
        if self.store is not None and self._account_id():
            try:
                self.store.bump_stat(self._account_id(), self._today(), "requests", 1)
            except Exception:  # noqa: BLE001
                pass

    def persist_and_display_risk(self) -> dict:
        """风险指标：把内存计数相对上次读取的增量持久化到 acc_stats（当日），
        返回「当日持久累计值」供面板展示——跨重启保留、按自然日归零。
        账号级锁防止 /risk 并发读取导致同一差量重复入库。"""
        with self._risk_lock:
            return self._persist_and_display_risk_locked()

    def _persist_and_display_risk_locked(self) -> dict:
        stats: dict = {}
        try:
            stats = dict(self.client.risk_stats() or {}) if self.client is not None else {}
        except Exception:  # noqa: BLE001
            stats = {}
        if not stats:
            return stats
        if self.store is None or not self._account_id():
            return stats
        day = self._today()
        last = self._risk_last_read or {}
        try:
            for m in self.RISK_METRICS:
                now_v = int(stats.get(m) or 0)
                prev = int(last.get(m) or 0)
                delta = now_v - prev
                if delta > 0:
                    self.store.bump_stat(self._account_id(), day, m, delta)
                persisted = int(self.store.get_stat(self._account_id(), day, m))
                # 持久累计值恒 ≥ 本进程内存计数（内存只是本进程的子集）
                stats[m] = max(persisted, now_v)
                last[m] = now_v
            hit, miss = int(stats.get("cache_hit") or 0), int(stats.get("cache_miss") or 0)
            stats["cache_hit_rate"] = round(hit / (hit + miss), 3) if (hit + miss) else 0.0
            self._risk_last_read = last
        except Exception:  # noqa: BLE001
            pass
        return stats


def dispose_client(client) -> None:
    """账号池重建时释放旧客户端独占资源。只关实例自有的对象
    （如 DeepSeek 的 _browser）；模块级共享缓存一律不动。"""
    if client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
            return
        except Exception:  # noqa: BLE001
            pass
    browser = getattr(client, "_browser", None)
    if browser is not None and hasattr(browser, "close"):
        try:
            browser.close()
        except Exception:  # noqa: BLE001
            pass
    # 复用长连接（DeepSeek 的 _http_conn）也一并关闭：池重建时旧客户端
    # 被丢弃，不关则每次重建泄漏一个套接字（2026-10-30 审计 DS-P3）
    conn = getattr(client, "_http_conn", None)
    if conn is not None and hasattr(conn, "close"):
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


class GenericClientPool:
    """按 provider 维护账号客户端池。

    参数：
      build_config(store, account) -> config
      client_factory(config, logger) -> client（需实现 chat_completion /
        stream_chat_completion）
    """

    def __init__(
        self,
        store: Store,
        provider: str,
        logger: Logger,
        build_config: Callable[[Store, dict], object],
        client_factory: Callable[[object, Logger], object],
    ) -> None:
        self.store = store
        self.provider = provider
        self.logger = logger
        self._build_config = build_config
        self._client_factory = client_factory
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

        accounts = self.store.list_accounts(self.provider)
        want = {a["id"] for a in accounts if a.get("enabled")}
        for aid in list(self._clients.keys()):
            if aid not in want:
                self._clients.pop(aid, None)
        for a in accounts:
            if not a.get("enabled"):
                continue
            cached = self._clients.get(a["id"])
            if (
                cached
                and cached.account.get("updated_at") == a.get("updated_at")
                and (cached.account.get("health") or "") == (a.get("health") or "")
                and (cached.account.get("auth_token") or "") == (a.get("auth_token") or "")
            ):
                # updated_at 是 time.time()，Windows 粒度 ~15.6ms：同 tick 内
                # 的两次写完全相等，只比它会漏掉 health 的真实变化
                #（test_pick_recovers_after_health_reset 实测撞线，2026-11-02）。
                # auth_token 也要比：set_account_health 写轮换出的新 token 时
                # 不碰 updated_at，不比则池子一直拿死 token（2026-11-02 复审）
                continue
            try:
                cfg = self._build_config(self.store, a)
                client = self._client_factory(cfg, self.logger)
                old = self._clients.get(a["id"])
                ac = AccountClient(a, client, cfg, store=self.store)
                if old:
                    ac.cooldown_until = old.cooldown_until
                    ac.rate_hits = old.rate_hits
                    dispose_client(old.client)
                self._clients[a["id"]] = ac
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("账号 %s 初始化失败: %s", a.get("name"), exc)

    def refresh(self) -> None:
        with self._lock:
            # 先逐个释放旧客户端再清空：直接 clear() 会让持久连接/千问隐藏
            # 中继等资源脱离 dispose 路径，每次面板改账号都泄漏一批
            #（_sync 的重建路径有 dispose，refresh 绕过了它——2026-11-02 审查）
            for old in self._clients.values():
                try:
                    dispose_client(old.client)
                except Exception as exc:  # noqa: BLE001
                    self.logger.warning(
                        "释放旧客户端失败（%s）: %s", old.account.get("name"), exc
                    )
            self._clients.clear()
            self._last_sync = 0.0
            self._sync()

    def available(self) -> list[AccountClient]:
        with self._lock:
            self._sync()
            return list(self._clients.values())

    def pick(self, exclude: set[str] | None = None,
             allowed: set[str] | None = None,
             prefer: str | None = None,
             single_active: bool = False) -> AccountClient | None:
        """轮询选一个"健康"的可用账号，可排除 / 限定范围 / 优先指定。

        全部处于冷却时，只有冷却快结束（≤45 秒）才勉强放行，
        否则返回 None，让上层直接告诉用户"稍后再试"，避免继续撞限流。
        """
        exclude = exclude or set()
        with self._lock:
            self._sync()
            def enabled(c) -> bool:
                # 库里 enabled=0（用户停用/连续鉴权失败自动停用）绝不参与选号
                return int(c.account.get("enabled", 1) or 0) != 0

            items = [c for c in self._clients.values()
                     if c.account["id"] not in exclude and c.healthy() and enabled(c)
                     and (c.account.get("health") or "ok") != "expired"
                     and account_ready(c.account) and not c.daily_exhausted()
                     and not (single_active and c.lease_busy())]
            if not items:
                cooling = [c for c in self._clients.values()
                           if c.account["id"] not in exclude and enabled(c)
                           and (c.account.get("health") or "ok") != "expired"
                           and account_ready(c.account)
                           and not c.daily_exhausted()
                           and not (single_active and c.lease_busy())]
                cooling = [c for c in cooling if c.cooldown_left() <= 45]
                items = cooling
            if allowed:
                items = [c for c in items if c.account["id"] in allowed]
            if not items:
                return None
            # 两级选号：库里 health 标记为 error/expired 的账号不参与轮询，
            # 只作兜底（好号全冷却时才轮到它们）。凭证过期的号只吃 600s
            # 内存冷却，冷却一过又会被选中——连续两次 auth 失败才自动停用，
            # 窗口期内请求反复撞死号（2026-10-29 冒烟实测）。
            # 重新登录或面板健康检查通过会把 health 置回 ok，恢复可选。
            good = [
                c
                for c in items
                if (c.account.get("health") or "ok") not in ("error", "expired")
            ]
            if good:
                items = good
            if prefer:
                # 粘性指向坏号时不再优先：换健康号重建会话（自动），
                # 成功后粘性自然更新
                for c in items:
                    if c.account["id"] == prefer:
                        return c
            self._rr = (self._rr + 1) % len(items)
            return items[self._rr]

    def all_busy(self, allowed: set[str] | None = None) -> bool:
        """所有能服务的账号都在租用中（网关据此回 409，不进冷却、不换号）。"""
        with self._lock:
            self._sync()
            items = [
                c for c in self._clients.values()
                if int(c.account.get("enabled", 1) or 0) != 0
                and (c.account.get("health") or "ok") != "expired"
                and account_ready(c.account)
                and not c.daily_exhausted()
            ]
        if allowed:
            items = [c for c in items if c.account["id"] in allowed]
        return bool(items) and all(c.lease_busy() for c in items)

    def cooldowns(self) -> dict[str, int]:
        """各账号剩余冷却秒数（>0 表示正在休息）。"""
        with self._lock:
            self._sync()
            return {aid: c.cooldown_left() for aid, c in self._clients.items()
                    if c.cooldown_left() > 0}

    def pick_by_id(self, account_id: str) -> AccountClient | None:
        with self._lock:
            self._sync()
            return self._clients.get(account_id)

