"""系统托盘：打开面板 / 开机自启 / 服务地址 / 退出。

两种入口：
- ``run_tray``  —— 阻塞式，跑在主线程，作为「纯后台模式」的程序主体。
- ``start_tray`` —— 线程式，保留给旧调用方（窗口模式里作附属托盘）。

托盘是否启用由设置项 tray_enabled 决定（默认开启）。
"""
from __future__ import annotations

import os
import threading
import webbrowser
from logging import Logger

APP_NAME = "webai2api"


def _tray_enabled() -> bool:
    try:
        from webai2api.paths import user_data_dir
        from webai2api.store import Store

        store = Store(user_data_dir() / "webai2api.db")
        return str(store.get_setting("tray_enabled", "true")).strip().lower() not in (
            "0", "false", "no", "off")
    except Exception:  # noqa: BLE001
        return True


def _build_icon(admin_url: str, base_url: str, logger: Logger):
    """构造 pystray.Icon（不启动）。所有平台相关导入都在此函数内。"""
    import pystray
    from PIL import Image

    from webai2api import autostart
    from webai2api.paths import resource_path

    icon_path = resource_path("assets", "webai2api.ico")
    try:
        image = (Image.open(icon_path) if icon_path.exists()
                 else Image.new("RGBA", (64, 64), (77, 107, 254, 255)))
    except Exception:  # noqa: BLE001
        image = Image.new("RGBA", (64, 64), (77, 107, 254, 255))

    def _open(icon=None, item=None):
        try:
            webbrowser.open(admin_url)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_autostart(icon=None, item=None):
        try:
            res = autostart.toggle()
            logger.info("开机自启切换: %s", res)
            if icon is not None:
                icon.menu = _menu()  # 刷新勾选状态
        except Exception as exc:  # noqa: BLE001
            logger.warning("切换开机自启失败: %s", exc)

    def _quit(icon=None, item=None):
        # 落盘由 run.py 的 _graceful_exit 负责；这里只停托盘循环
        try:
            if icon is not None:
                icon.stop()
        except Exception:  # noqa: BLE001
            pass

    def _menu():
        return pystray.Menu(
            pystray.MenuItem("打开面板", _open, default=True),
            pystray.MenuItem(
                "开机自启",
                _toggle_autostart,
                checked=lambda _item: autostart.is_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f"服务 {base_url}", lambda *_: None, enabled=False),
            pystray.MenuItem("退出", _quit),
        )

    icon = pystray.Icon(APP_NAME, image, f"{APP_NAME} · {base_url}", _menu())
    return icon


def run_tray(admin_url: str, base_url: str, logger: Logger) -> bool:
    """阻塞式托盘主循环（纯后台模式）。在 Windows 上应放主线程。

    返回 True = 用户点了「退出」（可以安全关服务）；
    返回 False = 托盘不可用/被禁用（调用方应保持服务常驻）。
    """
    if os.name != "nt":
        logger.warning("非 Windows 平台，托盘不可用；服务仍在后台运行")
        return False
    if not _tray_enabled():
        logger.info("托盘已在设置中关闭，服务保持后台运行")
        return False
    try:
        icon = _build_icon(admin_url, base_url, logger)
        logger.info("系统托盘已启动（后台常驻）")
        icon.run()  # 阻塞，直到「退出」被调用
        return True  # 正常退出菜单触发
    except Exception as exc:  # noqa: BLE001
        logger.warning("托盘启动失败: %s", exc)
        return False


def start_tray(admin_url: str, logger: Logger) -> None:
    """兼容旧调用：线程式启动托盘。base_url 从 admin_url 推导。"""
    if os.name != "nt" or not _tray_enabled():
        return
    base_url = admin_url.replace("/admin", "/v1")
    try:
        icon = _build_icon(admin_url, base_url, logger)
        threading.Thread(target=icon.run, name="tray", daemon=True).start()
        logger.info("系统托盘已启动")
    except Exception as exc:  # noqa: BLE001
        logger.warning("托盘启动失败: %s", exc)
