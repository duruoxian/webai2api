"""中继进程状态机 + 单活跃槽（设计书 §5.1.2 / §7.9）。

两件事：

1. `ProcessState`：absent→spawning→ready→busy→stale→stopping 的合法迁移。
   非法迁移抛 `IllegalTransition`，测试直接断言这张表——状态机不能只活
   在注释里。
2. `ChatSlot`：每账号中继的在途判定（I1 单在途 / I2 单活动会话）。
   `try_begin_chat` 的所有判定都在 `runtime.lock` 内完成；`/chat` 准入
   只看它，`has_active()` 改为 `slot.any_busy()`。

`max_inflight`：单活跃槽平台 = 1；不带单活跃的宿主（qwen 旧路径）为 64，
即「记录在途但不拒绝第二路」——语义不变，只是多一份观测。
"""
from __future__ import annotations

import json
import queue
import threading
import time
from enum import Enum
from typing import Any


class ProcessState(str, Enum):
    ABSENT = "absent"
    SPAWNING = "spawning"
    READY = "ready"
    BUSY = "busy"
    STALE = "stale"
    STOPPING = "stopping"


TRANSITIONS: dict[ProcessState, frozenset[ProcessState]] = {
    ProcessState.ABSENT: frozenset({ProcessState.SPAWNING}),
    ProcessState.SPAWNING: frozenset({ProcessState.READY, ProcessState.STOPPING,
                                      ProcessState.ABSENT}),
    ProcessState.READY: frozenset({ProcessState.BUSY, ProcessState.STALE,
                                   ProcessState.STOPPING}),
    ProcessState.BUSY: frozenset({ProcessState.READY, ProcessState.STALE,
                                  ProcessState.STOPPING}),
    ProcessState.STALE: frozenset({ProcessState.READY, ProcessState.STOPPING}),
    ProcessState.STOPPING: frozenset({ProcessState.ABSENT}),
}


class IllegalTransition(RuntimeError):
    def __init__(self, current: ProcessState, target: ProcessState) -> None:
        super().__init__(f"illegal relay state transition: {current.value} -> {target.value}")
        self.current = current
        self.target = target


class StateMachine:
    """带历史的最小状态机。

    `to()` **不加锁**：调用方（SessionRuntime）已持 `runtime.lock`。这样
    同一把非重入锁不会被嵌套获取，迁移判定与槽判定在同一临界区完成。
    """

    def __init__(self, state: ProcessState = ProcessState.ABSENT) -> None:
        self._state = state
        self.history: list[str] = [state.value]

    @property
    def state(self) -> ProcessState:
        return self._state

    def can(self, target: ProcessState) -> bool:
        return target in TRANSITIONS[self._state]

    def to(self, target: ProcessState) -> ProcessState:
        target = ProcessState(target)
        if target not in TRANSITIONS[self._state]:
            raise IllegalTransition(self._state, target)
        self._state = target
        self.history.append(target.value)
        return target

    def __repr__(self) -> str:  # pragma: no cover - debug only
        return f"StateMachine({self._state.value})"


class Tombstones:
    """req_id 的短时墓碑；`add(ttl)` 后 `has()` 才为真，过期自动清。"""

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._items: dict[str, float] = {}
        self._lock = threading.Lock()

    def add(self, key: str, ttl: float) -> None:
        if not key:
            return
        with self._lock:
            self._items[key] = self._clock() + max(0.0, ttl)

    def has(self, key: str) -> bool:
        now = self._clock()
        with self._lock:
            self._prune(now)
            return key in self._items

    def _prune(self, now: float) -> None:
        for key, expires in list(self._items.items()):
            if expires <= now:
                self._items.pop(key, None)

    def __len__(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return len(self._items)


class ChatSlot:
    """每账号在途判定。（`lock` 由 runtime 传入，通常为同一把 RLock。）

    `try_begin_chat(req_id, conv_key, hold_s) -> (ok, reason, retry_ms)`；
    `reason ∈ {"", "busy", "conv_hold"}`。`same_conv` 由 `conv_matches` 算，
    不塞进返回值（设计书 §7.9 的三元组签名）。
    """

    def __init__(self, *, single_active: bool = True, conv_hold_s: float = 0.0,
                 lock: threading.Lock | None = None, clock=time.time) -> None:
        self.single_active = bool(single_active)
        self.conv_hold_s = max(0.0, float(conv_hold_s))
        self.max_inflight = 1 if self.single_active else 64
        self._lock = lock or threading.Lock()
        self._clock = clock
        self._active: dict[str, dict[str, Any]] = {}
        self._maint: str = ""
        self._last_conv = ""
        self._last_end = 0.0
        self._started = 0.0

    # ── 判定 ────────────────────────────────────────────
    def chat_busy(self) -> bool:
        with self._lock:
            return bool(self._active)

    def any_busy(self) -> bool:
        with self._lock:
            return bool(self._active) or bool(self._maint)

    def conv_matches(self, conv_key: str) -> bool:
        key = str(conv_key or "")
        if not key:
            return False
        with self._lock:
            return any(item["conv_key"] == key for item in self._active.values())

    def busy_age_ms(self) -> int:
        with self._lock:
            if not self._active:
                return 0
            started = min(item["started_at"] for item in self._active.values())
        return max(0, int((self._clock() - started) * 1000))

    def active_req_ids(self) -> list[str]:
        with self._lock:
            return list(self._active)

    # ── 占用 ────────────────────────────────────────────
    def try_begin_chat(self, req_id: str, conv_key: str = "",
                       hold_s: float | None = None) -> tuple[bool, str, int]:
        key = str(conv_key or "")
        hold = self.conv_hold_s if hold_s is None else max(0.0, float(hold_s))
        with self._lock:
            if self._maint:
                return False, "busy", 1000
            if len(self._active) >= self.max_inflight:
                return False, "busy", 1000
            if (key and hold > 0 and self._last_conv and key != self._last_conv
                    and not self._active):
                elapsed = self._clock() - self._last_end
                if elapsed < hold:
                    return False, "conv_hold", max(1, int((hold - elapsed) * 1000))
            self._active[str(req_id)] = {
                "conv_key": key,
                "started_at": self._clock(),
            }
            return True, "", 0

    def end(self, req_id: str) -> None:
        with self._lock:
            item = self._active.pop(str(req_id), None)
            if item and item.get("conv_key"):
                self._last_conv = item["conv_key"]
                self._last_end = self._clock()

    def try_begin_maint(self, owner: str = "delete") -> bool:
        with self._lock:
            if self._active or self._maint:
                return False
            self._maint = str(owner or "delete")
            return True

    def end_maint(self, owner: str = "delete") -> None:
        with self._lock:
            if self._maint == str(owner or "delete"):
                self._maint = ""

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "active": sorted(self._active),
                "maint": self._maint,
                "last_conv": self._last_conv,
                "last_end": self._last_end,
                "single_active": self.single_active,
            }


class SessionRuntime:
    """一个中继进程的运行时：状态机 + 槽 + 页面句柄 + 事件队列。"""

    def __init__(self, acc_id: str, *, kind: str, token: str = "",
                 single_active: bool = True, conv_hold_s: float = 0.0,
                 egress_mode: str = "system", host_version: str = "",
                 clock=time.time) -> None:
        self.acc_id = str(acc_id)
        self.kind = str(kind)
        self.token = str(token)
        self.egress_mode = str(egress_mode or "system")
        self.host_version = str(host_version)
        self.started_at = clock()
        # RLock：槽判定与状态迁移刻意共用同一临界区（runtime.lock 内判定），
        # 嵌套获取（mark_idle → slot.chat_busy）必须是可重入的。
        self.lock = threading.RLock()
        self.machine = StateMachine()
        self.slot = ChatSlot(single_active=single_active, conv_hold_s=conv_hold_s,
                             lock=self.lock)
        self.queues: dict[str, queue.Queue] = {}
        self.js_lock = threading.Lock()
        self.window = None
        self.ready = False
        self.logged_in = False
        self.page_build = ""
        self.selectors_ok = False
        self.stop_capable = False
        self.stop = threading.Event()
        self.reload_needed = threading.Event()
        self.stop_tombstones = Tombstones(clock)
        self.chat_tombstones = Tombstones(clock)
        self.replay: dict[str, list[dict]] = {}
        self._selector_failures = 0
        self._clock = clock

    # ── 状态机 ──────────────────────────────────────────
    @property
    def state(self) -> ProcessState:
        return self.machine.state

    def to(self, state: ProcessState) -> ProcessState:
        return self.machine.to(state)

    def mark_ready(self) -> None:
        self.ready = True
        with self.lock:
            if self.machine.state in (ProcessState.READY, ProcessState.BUSY):
                return
            self.machine.to(ProcessState.READY)

    def mark_busy(self) -> None:
        with self.lock:
            if self.machine.state == ProcessState.READY:
                self.machine.to(ProcessState.BUSY)

    def mark_idle(self) -> None:
        with self.lock:
            if self.machine.state == ProcessState.BUSY and not self.slot.chat_busy():
                self.machine.to(ProcessState.READY)

    def mark_stale(self) -> None:
        with self.lock:
            if self.machine.state in (ProcessState.READY, ProcessState.BUSY):
                self.machine.to(ProcessState.STALE)
        self.ready = False

    def mark_healthy(self) -> None:
        """探针恢复：stale → ready（页面改版恢复后不必重启进程）。"""
        with self.lock:
            if self.machine.state == ProcessState.STALE:
                self.machine.to(ProcessState.READY)
                self._selector_failures = 0

    def stopping(self) -> None:
        with self.lock:
            if self.machine.state not in (ProcessState.STOPPING, ProcessState.ABSENT):
                self.machine.to(ProcessState.STOPPING)
        self.ready = False

    def ended(self) -> None:
        with self.lock:
            if self.machine.state == ProcessState.STOPPING:
                self.machine.to(ProcessState.ABSENT)

    # ── 探针结果 ────────────────────────────────────────
    def note_selectors(self, ok: bool) -> bool:
        """连续两次 selectors 失败 → web_changed（stale）。返回是否已转 stale。"""
        with self.lock:
            if ok:
                self._selector_failures = 0
                return False
            self._selector_failures += 1
            failures = self._selector_failures
        if failures >= 2:
            self.mark_stale()
            return True
        return False

    def set_login(self, ok: bool) -> None:
        self.logged_in = bool(ok)
        if not ok:
            self.mark_stale()

    # ── 事件 ────────────────────────────────────────────
    def register_queue(self, req_id: str, maxsize: int = 2000) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=maxsize)
        with self.lock:
            self.queues[str(req_id)] = q
        return q

    def drop_queue(self, req_id: str) -> None:
        with self.lock:
            self.queues.pop(str(req_id), None)

    def push(self, req_id: str, kind: str, data: str) -> bool:
        with self.lock:
            q = self.queues.get(str(req_id))
        if q is not None:
            try:
                q.put((kind, data), timeout=5)
            except Exception:  # noqa: BLE001
                pass
        if kind == "error":
            try:
                obj = json.loads(data or "{}")
            except Exception:  # noqa: BLE001
                obj = None
            if isinstance(obj, dict) and obj.get("reload"):
                self.reload_needed.set()
        return True

    def has_active(self) -> bool:
        return self.slot.any_busy()

    # ── 观测 ────────────────────────────────────────────
    def page_ready(self) -> bool:
        return bool(self.ready)

    def uptime_s(self) -> int:
        return max(0, int(self._clock() - self.started_at))

    def compat(self) -> str:
        if self.state == ProcessState.STALE:
            return "stale"
        if not self.selectors_ok:
            return "unknown"
        return "ok"

    def detail(self) -> dict:
        """11 键明细值（不含 account_id/url/port/pid；白名单在 server 侧）。"""
        return {
            "ok": self.ready and self.logged_in,
            "logged_in": self.logged_in,
            "active": self.slot.any_busy(),
            "busy_age_ms": self.slot.busy_age_ms(),
            "compat": self.compat(),
            "page_build": self.page_build,
            "page_ready": self.page_ready(),
            "selectors_ok": self.selectors_ok,
            "egress_mode": self.egress_mode,
            "uptime_s": self.uptime_s(),
            "version": self.host_version,
        }

    def public_health(self) -> dict:
        return {"ok": bool(self.ready), "active": self.slot.any_busy()}


__all__ = [
    "ChatSlot",
    "IllegalTransition",
    "ProcessState",
    "SessionRuntime",
    "StateMachine",
    "TRANSITIONS",
    "Tombstones",
]
