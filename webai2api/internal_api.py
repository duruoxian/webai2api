"""Magpie 插件内部接口（headless sidecar 专用）。

只监听回环，由插件带内部 Bearer 访问；不返回任何账号凭证（auth_token /
cookie 等）。插件据此完成账号发现、模型发现、登录编排与用量展示。
"""
from __future__ import annotations

import hmac
import html
import ipaddress
import threading
import time
from logging import Logger

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .login import valid_account_id
from .providers import PUBLIC_PROVIDERS

# sidecar 启动时刻：插件轮询登录状态时据此识别「服务重启过」——重启后
# 内存里的登录会话（_procs）已丢失，状态文件会永远停在 opening/waiting，
# 插件必须尽快改走「认领已完成登录」的兜底路径，而不是干等超时。
STARTED_AT = time.time()


def create_internal_router(
    store, registry, login_mgr, logger: Logger, token: str
) -> APIRouter:
    router = APIRouter(prefix="/internal")
    want = str(token or "").encode("utf-8")
    start_lock = threading.Lock()

    def _authorized(request: Request) -> bool:
        host = request.client.host if request.client else ""
        try:
            ip = ipaddress.ip_address(host)
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            local = ip.is_loopback
        except ValueError:
            local = host == "localhost"
        if not local or any(request.headers.get(h) for h in (
            "forwarded", "x-forwarded-for", "cf-connecting-ip", "cf-ray"
        )):
            return False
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
                # note 记账号在 Magpie 侧对应的 auth key（对账用）；hint 只给
                # API Key 类平台的末四位，二者都不泄露完整凭证。
                "note": a.get("note", "") or "",
                "created_at": float(a.get("created_at") or 0),
                "login_pending": await run_in_threadpool(login_mgr.is_pending, a["id"]),
                "hint": (
                    str(a.get("auth_token") or "")[-4:]
                    if a.get("provider") == "cantrust"
                    else ""
                ),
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
        note = str(body.get("note") or "").strip()
        for a in await run_in_threadpool(store.list_accounts, platform):
            if str(a.get("auth_token") or "") == key:
                # 同 key 幂等；补记 Magpie 的 auth key，旧账号下次对账也能认出来。
                if note and not (a.get("note") or ""):
                    await run_in_threadpool(store.update_account, a["id"], note=note)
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
            store.add_account, platform, name, {"auth_token": key}, note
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

    @router.delete("/accounts/{account_id}")
    async def delete_account(account_id: str, request: Request):
        """Magpie 里已删掉的账号，插件对账时把 sidecar 的副本一并清掉。"""
        if not _authorized(request):
            return _deny()
        if not valid_account_id(account_id):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid account id"})
        result = await run_in_threadpool(login_mgr.delete_account, account_id)
        return JSONResponse(status_code=200 if result.get("ok") else 409, content=result)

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

        def _start():
            # 探测、占位和启动为一个管理器操作，双击不能并发创建多个窗口。
            with start_lock:
                existing = login_mgr.active(platform)
                if existing:
                    return {"ok": True, "session": existing, "account_id": existing, "reused": True}
                ready = login_mgr.pending(platform)
                if ready:
                    return {"ok": True, "session": ready, "account_id": ready, "reused": True}
                acc = store.add_account(platform, name, {}, "")
                res = login_mgr.start(acc["id"])
                if not res.get("ok"):
                    login_mgr.cancel(acc["id"])
                    return {"ok": False, "error": "登录启动失败，请关闭登录窗口后重试"}
                logger.info("插件登录开始: %s (%s)", acc["id"], platform)
                return {"ok": True, "session": acc["id"], "account_id": acc["id"]}

        return await run_in_threadpool(_start)

    @router.get("/login/status/{session}")
    async def login_status(session: str, request: Request):
        if not _authorized(request):
            return _deny()
        if not valid_account_id(session):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid session"})
        acc = await run_in_threadpool(store.get_account, session)
        if not acc:
            return JSONResponse(status_code=404, content={"ok": False, "error": "会话不存在"})
        return {
            "ok": True,
            "state": login_mgr.state(session),
            "account": {"id": acc["id"], "name": acc.get("name", "")},
            # 服务重启检测：值变化说明会话状态文件已不可信（见 STARTED_AT）
            "started_at": STARTED_AT,
        }

    @router.post("/login/claim/{session}")
    async def login_claim(session: str, request: Request):
        """轮询不消费，显式确认精确账号且未过期的成功结果。"""
        if not _authorized(request):
            return _deny()
        if not valid_account_id(session):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid session"})
        if not await run_in_threadpool(store.get_account_metadata, session):
            return JSONResponse(status_code=404, content={"ok": False, "error": "会话不存在"})
        if not await run_in_threadpool(login_mgr.claim, session):
            return JSONResponse(status_code=409, content={"ok": False, "error": "登录尚未完成、已过期或无法认领"})
        return {"ok": True, "account_id": session}

    @router.get("/login/pending/{platform}")
    async def login_pending(platform: str, request: Request):
        """认领「已完成登录、但 Magpie 没等到结果」的账号。

        sidecar 重启会把进行中的登录会话弄丢（内存 _procs 清空、状态文件
        停在 opening/waiting），但登录助手是独立进程、凭证照样会入库。
        插件发现服务重启后改调这个接口，直接把已完成的登录结果交回去。
        """
        if not _authorized(request):
            return _deny()
        platform = str(platform or "").strip().lower()
        if platform not in PUBLIC_PROVIDERS:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": "该平台暂未开放"}
            )
        acc_id = await run_in_threadpool(login_mgr.pending, platform)
        return {"ok": True, "account_id": acc_id}

    @router.post("/login/cancel/{session}")
    async def login_cancel(session: str, request: Request):
        if not _authorized(request):
            return _deny()
        if not valid_account_id(session):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid session"})
        result = await run_in_threadpool(login_mgr.cancel, session)
        return JSONResponse(status_code=200 if result.get("ok") else 409, content=result)

    @router.get("/login/{session}", response_class=HTMLResponse)
    async def login_page(session: str):
        """OAuth 流程里给浏览器看的静态提示页；不做任何敏感操作。"""
        return HTMLResponse(
            """<!doctype html><meta charset="utf-8">
<title>webai2api 登录</title>
<style>
body{font:15px/1.6 system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 24px;color:#222}
h1{font-size:18px} code{background:#f3f3f3;padding:1px 5px;border-radius:4px}
</style>
<h1>登录窗口已打开</h1>
<p>请在弹出的窗口里完成登录，然后回到 Magpie。登录成功后账号会自动出现。</p>
<p>如果窗口没有出现，请回到 Magpie 重新点击该供应商的登录按钮。</p>
<p style="color:#888">session: <code>%s</code></p>"""
            % html.escape(session)
        )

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
