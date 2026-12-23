"""yuanbao driver：隐藏 WebView2 页面动作（P5）。

窗口创建与页面脚本在包外 `webai2api.yuanbao_browser`（包内契约禁止
出现窗口/服务端）；宿主的进程/状态/HTTP 契约仍归 BrowserSessionHost。
本文件只做：页面 bridge 生命周期、把 `/chat` 请求转给页面、停止/健康明细。
"""
from __future__ import annotations

import json

from .base import Driver, DriverError, DriverUnavailable, NotSupported

YUANBAO_DETAIL_KEYS = (
    "ok", "logged_in", "active", "busy_age_ms", "compat", "page_build",
    "page_ready", "selectors_ok", "egress_mode", "uptime_s", "version",
)


class YuanbaoDriver(Driver):
    kind = "yuanbao"
    provider = "yuanbao"
    detail_keys = YUANBAO_DETAIL_KEYS
    stop_capable = True

    def __init__(self) -> None:
        self._bridge = None
        self._window_error = ""

    def prepare(self, runtime, *, store=None, account: dict | None = None) -> None:
        if account is None or str(account.get("id") or "") != str(runtime.acc_id):
            raise DriverUnavailable("元宝账号资料不可用", code="account_unavailable")
        try:
            from ... import credential_mode

            if not credential_mode.profile_ready(account):
                raise DriverUnavailable(
                    "元宝登录态不存在，请在 Magpie 里重新登录该账号",
                    code="login_required",
                )
            # 登录态来自 profile；页面 worker 起来后会重新探测并在失效时纠正。
            runtime.logged_in = True
        except DriverUnavailable:
            raise
        except Exception:  # noqa: BLE001
            raise DriverUnavailable("元宝 profile 状态无法确认", code="profile_unavailable")
        try:
            from ...yuanbao_browser import YuanbaoBrowserBridge

            self._bridge = YuanbaoBrowserBridge(runtime, logger=getattr(self, "logger", None))
        except Exception as exc:  # noqa: BLE001
            raise DriverUnavailable(f"元宝页面桥初始化失败: {exc}", code="page_bridge_failed")

    def run_window(self, runtime, *, account: dict | None = None) -> None:
        """在宿主主线程运行 WebView2 事件循环，直到 runtime.stop。"""
        if self._bridge is None:
            return
        try:
            from ...yuanbao_browser import run_window

            run_window(runtime, self._bridge, account=account)
        except Exception as exc:  # noqa: BLE001
            self._window_error = str(exc)
            raise DriverError(f"元宝浏览器窗口失败: {str(exc)[:200]}", code="window_failed")

    def start_chat(self, runtime, req_id: str, req: dict) -> None:
        bridge = self._bridge
        if bridge is None or not getattr(bridge, "page_loaded", False):
            raise DriverUnavailable("元宝页面尚未就绪，请稍后重试", code="page_not_ready")
        if not runtime.logged_in:
            raise DriverUnavailable(
                "元宝登录已失效，请在 Magpie 里重新登录该账号",
                code="login_required", status=401,
            )
        body = req if isinstance(req, dict) else {}
        try:
            bridge.start_chat(req_id, body)
        except DriverUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"元宝页面发送失败: {str(exc)[:200]}", code="send_failed")

    def model_catalog(self, runtime) -> dict:
        bridge = self._bridge
        if bridge is None or not getattr(bridge, "page_loaded", False):
            raise DriverUnavailable("元宝页面尚未就绪", code="page_not_ready")
        if not runtime.logged_in:
            raise DriverUnavailable("元宝登录已失效", code="login_required", status=401)
        try:
            from ...yuanbao_browser import sanitize_model_catalog

            return sanitize_model_catalog(bridge.model_catalog())
        except Exception:  # noqa: BLE001
            # SDK errors can contain raw response data; never echo them.
            raise DriverError(
                "元宝模型目录读取失败", code="model_catalog_unavailable", status=502,
            ) from None

    def stop_chat(self, runtime, req_id: str) -> dict:
        bridge = self._bridge
        if bridge is None:
            return {"ok": False, "status": "unsupported", "mechanism": "no_bridge"}
        try:
            ok = bridge.stop_chat(req_id)
        except Exception:  # noqa: BLE001
            return {"ok": False, "status": "error", "mechanism": "page_abort"}
        if ok:
            return {"ok": True, "status": "stopped", "mechanism": "page_abort"}
        return {"ok": False, "status": "unknown_request", "mechanism": "page_abort"}

    def delete_chat(self, runtime, chat_id: str) -> dict:
        # 删除接口当前未确认站点语义：显式 501 delete_unsupported。
        raise NotSupported("delete unsupported", code="delete_unsupported")

    def health_detail(self, runtime) -> dict:
        detail = runtime.detail()
        detail["ok"] = bool(runtime.ready and runtime.logged_in)
        return {key: detail.get(key) for key in YUANBAO_DETAIL_KEYS}

    def close(self, runtime) -> None:
        try:
            runtime.stop.set()
        except Exception:  # noqa: BLE001
            pass


__all__ = ["YUANBAO_DETAIL_KEYS", "YuanbaoDriver"]
