"""Magpie 插件内部接口（headless sidecar 专用）。

只监听回环，由插件带内部 Bearer 访问；不返回任何账号凭证（auth_token /
cookie 等）。插件据此完成账号发现、模型发现、登录编排与用量展示。
"""
from __future__ import annotations

import hmac
import time
from logging import Logger

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .providers import PUBLIC_PROVIDERS


def create_internal_router(
    store, registry, login_mgr, logger: Logger, token: str
) -> APIRouter:
    router = APIRouter(prefix="/internal")
    want = str(token or "").encode("utf-8")

    def _authorized(request: Request) -> bool:
        raw = request.headers.get("authorization", "")
        if not raw.lower().startswith("bearer "):
            return False
        got = raw[7:].strip().encode("utf-8")
        return bool(want) and hmac.compare_digest(got, want)

    def _deny() -> JSONResponse:
        return JSONResponse(status_code=401, content={"ok": False, "error": "unauthorized"})

    async def _body(request: Request) -> dict:
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _today() -> str:
        return time.strftime("%Y-%m-%d")

    @router.get("/accounts")
    async def accounts(request: Request, platform: str = ""):
        if not _authorized(request):
            return _deny()
        rows = await run_in_threadpool(store.list_accounts, platform or None)
        today = _today()
        out = []
        for a in rows:
            out.append({
                "id": a.get("id", ""),
                "provider": a.get("provider", ""),
                "name": a.get("name", ""),
                "enabled": bool(a.get("enabled")),
                "health": a.get("health", "") or "",
                "today_requests": int(store.get_stat(a.get("id", ""), today, "requests") or 0),
            })
        return {"ok": True, "accounts": out}

    @router.post("/accounts")
    async def create_account(request: Request):
        """API Key 类平台（CanTrustAI）建账号：同 key 幂等，不返回 key。"""
        if not _authorized(request):
            return _deny()
        body = await _body(request)
        platform = str(body.get("platform") or "").strip().lower()
        if platform not in PUBLIC_PROVIDERS:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": "该平台暂未开放"}
            )
        key = str(body.get("key") or "").strip()
        if not key:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": "缺少 key"}
            )
        name = str(body.get("name") or f"{platform} 账号").strip() or f"{platform} 账号"
        for a in await run_in_threadpool(store.list_accounts, platform):
            if str(a.get("auth_token") or "") == key:
                return {
                    "ok": True,
                    "existing": True,
                    "account": {
                        "id": a["id"],
                        "name": a.get("name", ""),
                        "provider": platform,
                    },
                }
        acc = await run_in_threadpool(
            store.add_account, platform, name, {"auth_token": key}, ""
        )
        try:
            await run_in_threadpool(registry.refresh, platform)
        except Exception as exc:  # noqa: BLE001
            logger.warning("刷新账号池失败（不影响账号创建）: %s", exc)
        return {
            "ok": True,
            "account": {
                "id": acc["id"],
                "name": acc.get("name", ""),
                "provider": platform,
            },
        }

    @router.get("/usage")
    async def usage(request: Request, account: str = "", platform: str = ""):
        if not _authorized(request):
            return _deny()
        today = _today()
        if account:
            acc = await run_in_threadpool(store.get_account, account)
            if not acc:
                return JSONResponse(status_code=404, content={"ok": False, "error": "账号不存在"})
            n = int(store.get_stat(account, today, "requests") or 0)
            return {
                "ok": True,
                "usage": {
                    "windows": [{"name": "今日请求", "display": f"{n} 次", "aside": True}]
                },
            }
        accs = await run_in_threadpool(store.list_accounts, platform or None)
        n = sum(int(store.get_stat(a.get("id", ""), today, "requests") or 0) for a in accs)
        return {
            "ok": True,
            "usage": {
                "windows": [{"name": "今日请求", "display": f"{n} 次", "aside": True}]
            },
        }

    @router.post("/login/start")
    async def login_start(request: Request):
        if not _authorized(request):
            return _deny()
        body = await _body(request)
        platform = str(body.get("platform") or "").strip().lower()
        if platform not in PUBLIC_PROVIDERS:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": "该平台暂未开放"}
            )
        name = str(body.get("name") or "登录中").strip() or "登录中"
        acc = await run_in_threadpool(store.add_account, platform, name, {}, "")
        res = await run_in_threadpool(login_mgr.start, acc["id"])
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error", "登录启动失败")}
        logger.info("插件登录开始: %s (%s)", acc["id"], platform)
        return {"ok": True, "session": acc["id"], "account_id": acc["id"]}

    @router.get("/login/status/{session}")
    async def login_status(session: str, request: Request):
        if not _authorized(request):
            return _deny()
        acc = await run_in_threadpool(store.get_account, session)
        if not acc:
            return JSONResponse(status_code=404, content={"ok": False, "error": "会话不存在"})
        return {
            "ok": True,
            "state": login_mgr.state(session),
            "account": {"id": acc["id"], "name": acc.get("name", "")},
        }

    @router.post("/login/cancel/{session}")
    async def login_cancel(session: str, request: Request):
        if not _authorized(request):
            return _deny()
        return await run_in_threadpool(login_mgr.cancel, session)

    @router.post("/checkin")
    async def checkin(request: Request):
        if not _authorized(request):
            return _deny()
        # M1：五家网页版暂无统一签到接口；先返回 inactive，有活动再实现。
        return {"ok": True, "outcome": "inactive"}

    @router.post("/refresh")
    async def refresh(request: Request):
        if not _authorized(request):
            return _deny()
        body = await _body(request)
        account = str(body.get("account") or "").strip()
        if not account:
            return {"ok": False, "error": "缺少 account"}
        acc = await run_in_threadpool(store.get_account, account)
        if not acc:
            return JSONResponse(status_code=404, content={"ok": False, "error": "账号不存在"})
        return {"ok": True, "state": login_mgr.state(account)}

    return router
