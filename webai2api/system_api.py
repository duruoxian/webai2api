"""本机系统集成接口：托盘/开机自启/备份/日志/错误。

这些操作只对本机有意义，因此沿用管理端 token 鉴权。
"""
from __future__ import annotations

import os
import subprocess
import sys
from logging import Logger

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool

from .store import Store

router = APIRouter(prefix="/admin/api")


def _hidden_kwargs() -> dict:
    if os.name != "nt":
        return {}
    return {"creationflags": 0x08000000}


def _startup_dir() -> str:
    return os.path.join(
        os.environ.get("APPDATA", ""),
        r"Microsoft\Windows\Start Menu\Programs\Startup",
    )


def _startup_lnk() -> str:
    return os.path.join(_startup_dir(), "webai2api.lnk")


def _exe_path() -> str:
    if getattr(sys, "frozen", False):
        return sys.executable
    return os.path.abspath(sys.argv[0])


def autostart_enabled() -> bool:
    from . import autostart

    return autostart.is_enabled()


def set_autostart(enabled: bool) -> bool:
    """统一走 autostart 模块（HKCU Run + 迁移旧 .lnk）。"""
    from . import autostart

    res = autostart.enable() if enabled else autostart.disable()
    return bool(res.get("ok"))


def create_system_router(store: Store, logger: Logger) -> APIRouter:
    # 复用管理端 token：延迟导入避免循环依赖
    from .admin_api import _TOKENS

    # 函数内创建 router（遮蔽模块级单例），理由同 admin_api
    router = APIRouter(prefix="/admin/api")

    def _guard(request: Request):
        # 2026-11-28 用户拍板：面板无密码（同 admin_api._guard）。
        # 本路由全部挂在 /admin/api 前缀下，由中间件限制为本机访问。
        return None

    @router.get("/system")
    async def system_state(request: Request):
        g = _guard(request)
        if g:
            return g
        bdir = store.db_path.parent / "backups"
        backups = []
        if bdir.exists():
            for f in sorted(bdir.glob("webai2api-*.db"), reverse=True)[:10]:
                backups.append({"name": f.name, "size": f.stat().st_size})
        return {
            "ok": True,
            "autostart": autostart_enabled(),
            "backups": backups,
            "data_dir": str(store.db_path.parent),
            "usage_db": store.usage_db_size(),
        }

    @router.post("/system/autostart")
    async def set_auto(request: Request):
        g = _guard(request)
        if g:
            return g
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            return {"ok": False, "error": "开机自启需要指定开启或关闭"}
        enabled = body["enabled"]
        ok = await run_in_threadpool(set_autostart, enabled)
        actual = autostart_enabled()
        if not ok or actual != enabled:
            return {"ok": False, "autostart": actual,
                    "error": "开机自启未能完成设置，请检查程序路径和 Windows 启动项权限。"}
        return {"ok": True, "autostart": actual}

    @router.post("/system/backup")
    async def make_backup(request: Request):
        g = _guard(request)
        if g:
            return g
        path = await run_in_threadpool(store.auto_backup)
        return {"ok": True, "file": path.name if path else ""}

    @router.post("/system/usage/clean")
    async def clean_usage(request: Request):
        """立即按当前保留天数清理用量，并回收空间。"""
        g = _guard(request)
        if g:
            return g
        try:
            body = await request.json()
        except Exception:
            body = {}
        retain = int(body.get("days", 0) or 0)
        if retain <= 0:
            return {"ok": False, "error": "请先把保留天数设为大于 0 的值"}
        removed = await run_in_threadpool(store.prune_usage, retain)
        await run_in_threadpool(store.checkpoint)
        if removed:
            await run_in_threadpool(store.vacuum)
        return {"ok": True, "removed": removed, "usage_db": await run_in_threadpool(store.usage_db_size)}

    @router.get("/system/logs")
    async def logs(request: Request, lines: int = 200):
        g = _guard(request)
        if g:
            return g
        # run.py records the actual file after any permissions fallback.
        path = getattr(request.app.state, "log_path", None)
        if not path:
            override = os.environ.get("WAPI_DATA_DIR", "").strip()
            if override:
                base = os.path.join(os.path.expanduser(override), "logs")
            elif getattr(sys, "frozen", False):
                base = os.path.dirname(sys.executable)
            else:
                base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            path = os.path.join(base, "webai2api.log")
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-max(1, min(int(lines or 200), 2000)):]
        except FileNotFoundError:
            tail = []
        return {"ok": True, "lines": [x.rstrip("\n") for x in tail]}

    @router.get("/system/errors")
    async def errors(request: Request):
        g = _guard(request)
        if g:
            return g
        return {"ok": True, "errors": list(reversed(getattr(
            request.app.state, "recent_errors", [])[-20:]))}

    @router.post("/system/shutdown")
    async def shutdown(request: Request):
        g = _guard(request)
        if g:
            return g
        callback = getattr(request.app.state, "shutdown_callback", None)
        if not callable(callback):
            return {"ok": False, "error": "当前启动方式不支持从面板退出，请在启动程序中关闭服务。"}
        logger.info("收到面板退出请求，正在退出")
        # 主入口会通知托盘、等待 HTTP 响应发送完毕，再关闭数据库并撤销端口文件。
        callback()
        return {"ok": True}

    return router
