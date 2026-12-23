"""Driver 抽象（设计书 §5.1.2 / §7.4）。

一个 driver = 一个站点的「页面内动作」：怎么发、怎么停、怎么删、健康明细。
进程生命周期、状态文件、HTTP 契约、单活跃槽都在宿主里，driver 不碰这些
（Y-05：`drivers/` 内不得创建浏览器窗口、不得起 HTTP 服务端、不得读写
状态文件）。

事件词表恰好五类：`meta/delta/reasoning/done/error`。第六种会被中继
静默丢弃（旧客户端只认这五种，见 `adapters/qwen/client.py` 的解析）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

EVENT_KINDS = ("meta", "delta", "reasoning", "done", "error")


class DriverError(RuntimeError):
    """driver 层错误；status 给宿主映射 HTTP 状态码。"""

    status = 503
    code = "driver_error"

    def __init__(self, message: str, *, code: str | None = None,
                 status: int | None = None) -> None:
        super().__init__(message)
        self.code = code or self.code
        self.status = int(status or self.status)


class DriverUnavailable(DriverError):
    """页面还没就绪 / 驱动尚未实现 → 503。"""

    status = 503
    code = "driver_unavailable"


class NotSupported(DriverError):
    """该 driver 不支持这个动作 → 501。"""

    status = 501
    code = "not_supported"


class Driver(ABC):
    """站点驱动接口；宿主只通过这里调用页面。"""

    kind: str = ""
    provider: str = ""
    #: /health?detail=1 允许返回的键（白名单，顺序即输出顺序）
    detail_keys: tuple[str, ...] = ()
    #: 该 kind 的进程体是否整段委托给旧实现（qwen_relay）
    delegates_to_legacy: bool = False
    #: 页面侧是否有可用的停止手段（false → 终帧 done{stop:"unsupported"}）
    stop_capable: bool = False

    # ── 进程入口（非委托型 driver 才实现）───────────────
    def run(self, acc_id: str, *, quiet: bool = False) -> None:
        raise NotImplementedError(f"{self.kind} driver has no host runtime")

    # ── 页面 ────────────────────────────────────────────
    def prepare(self, runtime, *, store=None, account: dict | None = None) -> None:
        """页面就绪后调用一次（注入脚本 / 定位元素）。"""

    @abstractmethod
    def start_chat(self, runtime, req_id: str, req: dict) -> None:
        """把一次对话交给页面；事件经 `runtime.push` 回传。"""

    def stop_chat(self, runtime, req_id: str) -> dict:
        return {"ok": False, "status": "unsupported"}

    def delete_chat(self, runtime, chat_id: str) -> dict:
        raise NotSupported("delete unsupported", code="delete_unsupported")

    def health_detail(self, runtime) -> dict:
        return runtime.detail()

    def close(self, runtime) -> None:
        """进程收尾（关窗口等）。"""

    # ── 白名单 ──────────────────────────────────────────
    FORBIDDEN_KEYS = ("account_id", "url", "port", "pid", "conv_key",
                      "conversation_id", "chat_id", "token")

    def whitelisted(self, detail: dict) -> dict:
        """只输出 detail_keys 且永不含身份/地址/端口/pid/对话 id。"""
        out: dict = {}
        for key in self.detail_keys:
            if key in self.FORBIDDEN_KEYS:
                continue
            if key in detail:
                out[key] = detail[key]
        return out


__all__ = [
    "EVENT_KINDS",
    "Driver",
    "DriverError",
    "DriverUnavailable",
    "NotSupported",
]
