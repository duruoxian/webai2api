"""qwen driver：包装现有 `qwen_relay`，不复制实现（设计书 §5.1.2）。

P4.5 的边界：`qwen_relay.py` 本体一版不动（13 个被引用符号原样保留），
所以 qwen 的进程体、窗口、HTTP 服务仍由 `qwen_relay` 提供；宿主只做
分派与健康字段收敛（`url/account_id` 在边界上被剥掉，只回 3 键）。

Y-07「qwen 宿主逐字节等价」需要把 qwen 进程体搬进 `browser_session`，
那要求改 `qwen_relay`——不在 P4.5 的允许路径内，留给 P5 的
`WAPI_BROWSER_HOST=v2` 切换。
"""
from __future__ import annotations

from .base import Driver

LEGACY_DETAIL_KEYS = ("ok", "logged_in", "active")


class QwenDriver(Driver):
    kind = "qwen"
    provider = "qwen"
    detail_keys = LEGACY_DETAIL_KEYS
    delegates_to_legacy = True

    def run(self, acc_id: str, *, quiet: bool = False) -> None:
        from ... import qwen_relay

        qwen_relay.run_qwen_relay(acc_id, quiet=quiet)

    def start_chat(self, runtime, req_id: str, req: dict) -> None:
        raise NotImplementedError(
            "qwen chat runs inside the legacy qwen_relay process"
        )

    def health_detail(self, runtime) -> dict:
        """复用旧实现的状态源，只保留 3 键（不造假字段，也不泄 url）。"""
        from ... import qwen_relay

        try:
            payload = qwen_relay._health_payload(runtime)
        except Exception:  # noqa: BLE001
            payload = {"ok": bool(getattr(runtime, "ready", False)),
                       "logged_in": bool(getattr(runtime, "logged_in", False)),
                       "active": bool(runtime.has_active())}
        return {key: payload.get(key) for key in LEGACY_DETAIL_KEYS
                if key in payload}


__all__ = ["LEGACY_DETAIL_KEYS", "QwenDriver"]
