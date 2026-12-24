"""Magpie 插件内部接口（headless sidecar 专用）。

只监听回环，由插件带内部 Bearer 访问；不返回任何账号凭证（auth_token /
cookie 等）。插件据此完成账号发现、模型发现、登录编排与用量展示。
"""
from __future__ import annotations

import hmac
import html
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

    @router.get("/meta")
    async def meta(request: Request):
        """协议/能力协商（P1 W-07）：只回版本与能力位，不含任何账号数据。

        版本轴分开：``protocol_version`` 只与插件 EXPECTED_PROTOCOL_VERSION 比较；
        ``core_version`` 只作诊断，两者不得互相比较（§5.9）。
        """
        if not _authorized(request):
            return _deny()
        import os

        from . import __version__ as core_version
        from .platform.paths import platform_id

        try:
            plat = platform_id()
        except Exception:  # noqa: BLE001
            plat = f"{os.name}-unknown"
        relay_ok = os.name == "nt"
        capabilities = {
            "qwen_relay": {
                "supported": relay_ok,
                "reason": "" if relay_ok else "windows_only",
                "engine": "webview2" if relay_ok else "",
            },
            "qwen_direct": {"supported": True, "reason": "", "engine": "http"},
            # 元宝网页中继：Windows + WebView2；非 Windows 不注册可服务账号。
            "yuanbao_relay": {
                "supported": relay_ok,
                "reason": "" if relay_ok else "windows_only",
                "engine": "webview2" if relay_ok else "",
            },
            "adapter_kinds": {p: "web" for p in PUBLIC_PROVIDERS},
            # 网关拥有规范降级链；插件只透传 x-webai2api-fallback。
            "model_fallback": "gateway",
            "model_discovery": {"supported": True, "structured": True},
            "legacyDeepSeek": {
                "supported": True,
                "request_only": True,
                "models": ["deepseek-chat", "deepseek-r1", "deepseek-reasoner"],
            },
        }
        return {
            "ok": True,
            "protocol_version": 1,
            "core_version": core_version,
            "build_id": os.environ.get("WEBAI2API_BUILD_ID", ""),
            "platform": plat,
            "capabilities": capabilities,
        }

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
                # note 记账号在 Magpie 侧对应的 auth key（对账用）；hint 保留
                # 字段名但恒为空串（旧插件按字段名读取，响应形状不变）。
                "note": a.get("note", "") or "",
                "created_at": float(a.get("created_at") or 0),
                "login_pending": await run_in_threadpool(login_mgr.is_pending, a["id"]),
                "hint": "",
                "today_requests": int(store.get_stat(a.get("id", ""), today, "requests") or 0),
            })
        return {"ok": True, "accounts": out}

    @router.post("/accounts")
    async def create_account(request: Request):
        """面板/插件建号：同 key 幂等，不返回 key。"""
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
            acc = await run_in_threadpool(store.get_account_metadata, account)
            if not acc:
                return JSONResponse(status_code=404, content={"ok": False, "error": "账号不存在"})
            n = int(store.get_stat(account, today, "requests") or 0)
            # 同步把 sidecar 侧的过期/停用状态透给 Magpie 面板，
            # 避免 plugin-auth.json 仍显示「已登录」但模型静默消失。
            return {
                "ok": True,
                "usage": _account_usage_payload(acc, n),
            }
        accs = await run_in_threadpool(store.list_accounts, platform or None)
        n = sum(int(store.get_stat(a.get("id", ""), today, "requests") or 0) for a in accs)
        # 账号池模式：若该范围下已有账号且全部过期/停用，给出明确提示，
        # 其余情况保持原有「今日请求」展示不变。
        return {
            "ok": True,
            "usage": _pool_usage_payload(accs, n),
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
        # 同平台已有登录窗口时复用，重复点击不会再堆出多个 WebView2 窗口。
        existing = await run_in_threadpool(login_mgr.active, platform)
        if existing:
            return {"ok": True, "session": existing, "account_id": existing, "reused": True}
        # 上次登录已完成但 Magpie 没等到结果：直接认领，不重开窗口。
        ready = await run_in_threadpool(login_mgr.pending, platform)
        if ready:
            return {"ok": True, "session": ready, "account_id": ready, "reused": True}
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
        if not valid_account_id(session):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid session"})
        acc = await run_in_threadpool(store.get_account_metadata, session)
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
        """正常登录成功后显式确认，状态轮询本身不消费登录结果。"""
        if not _authorized(request):
            return _deny()
        if not valid_account_id(session):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid session"})
        acc = await run_in_threadpool(store.get_account_metadata, session)
        if not acc:
            return JSONResponse(status_code=404, content={"ok": False, "error": "会话不存在"})
        if not await run_in_threadpool(login_mgr.claim, session):
            return JSONResponse(status_code=409, content={"ok": False, "error": "登录尚未完成或无法认领"})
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
        # M1：四家网页版暂无统一签到接口；先返回 inactive，有活动再实现。
        return {"ok": True, "outcome": "inactive"}

    @router.post("/refresh")
    async def refresh(request: Request):
        if not _authorized(request):
            return _deny()
        body = await _body(request)
        account = str(body.get("account") or "").strip()
        if not account:
            return {"ok": False, "error": "缺少 account"}
        acc = await run_in_threadpool(store.get_account_metadata, account)
        if not acc:
            return JSONResponse(status_code=404, content={"ok": False, "error": "账号不存在"})
        return {"ok": True, "state": login_mgr.state(account)}

    @router.post("/models/discover")
    async def discover_models(request: Request):
        if not _authorized(request):
            return _deny()
        from . import catalog_sync

        body = await _body(request)
        provider = str(body.get("provider") or "").strip().lower() or None
        if provider and provider not in PUBLIC_PROVIDERS:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": "未知平台"}
            )
        force = bool(body.get("force", False))
        include_remote = bool(body.get("include_remote_rules", True))
        result = await run_in_threadpool(
            lambda: catalog_sync.sync(
                store,
                registry,
                provider=provider,
                force=force,
                include_remote_rules=include_remote,
                use_default_remote_rules=bool(getattr(request.app.state, "remote_rules_default", False)),
            )
        )
        models = await run_in_threadpool(registry.model_catalog)
        return {"ok": bool(result.get("ok")), **result, "models": models}

    return router


def _account_usage_payload(acc: dict, requests_today: int) -> dict:
    """Build /internal/usage payload, surfacing expired/disabled sidecar state."""
    base_window = {"name": "今日请求", "display": f"{requests_today} 次", "aside": True}
    health = str(acc.get("health") or "").strip().lower()
    enabled = int(acc.get("enabled", 1) or 0) != 0
    if health == "expired":
        return {
            "error": "登录已过期，请在 Magpie 删除此账号后重新登录",
            "windows": [{"name": "状态", "display": "已过期", "aside": True}, base_window],
        }
    if health == "keys_lost":
        return {
            "error": "本地凭据密钥失效，请重新登录",
            "windows": [{"name": "状态", "display": "密钥失效", "aside": True}, base_window],
        }
    if not enabled:
        return {
            "error": "账号已停用，请重新登录或重新启用",
            "windows": [{"name": "状态", "display": "已停用", "aside": True}, base_window],
        }
    return {"windows": [base_window]}


def _pool_usage_payload(accs: list[dict], requests_today: int) -> dict:
    """Build pool-level /internal/usage payload; warn only if all accounts unusable."""
    base_window = {"name": "今日请求", "display": f"{requests_today} 次", "aside": True}
    if accs:
        usable = any(
            int(a.get("enabled", 1) or 0) != 0
            and str(a.get("health") or "").strip().lower() not in ("expired", "keys_lost")
            for a in accs
        )
        if not usable:
            if any(str(a.get("health") or "").strip().lower() == "expired" for a in accs):
                return {
                    "error": "当前账号均已过期，请删除后重新登录",
                    "windows": [{"name": "状态", "display": "已过期", "aside": True}, base_window],
                }
            return {
                "error": "当前账号均已停用，请重新登录或启用",
                "windows": [{"name": "状态", "display": "已停用", "aside": True}, base_window],
            }
    return {"windows": [base_window]}
