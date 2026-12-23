"""webai2api 主应用。

把多家 AI 网页版反向代理成统一的 OpenAI 兼容 API，带中文管理面板。

启动：
    python -m webai2api
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import threading
import time
import re
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles

from . import __version__
from .admin_api import create_admin_router
from .gateway import create_gateway_router
from .health import HealthMonitor
from .login import LoginManager
from .paths import default_wasm_path, resource_path, user_data_dir
from .providers import ProviderRegistry
from .store import Store

WEB_DIR = resource_path("webai2api", "web")
if not WEB_DIR.exists():
    WEB_DIR = resource_path("web")

MAX_BODY_BYTES = 32 * 1024 * 1024
USAGE_CLEAN_INTERVAL = 6 * 3600


class _BodyLimitExceeded(Exception):
    pass


class _BodySizeLimit:
    """Bound actual received bytes without pre-reading unauthenticated requests."""
    def __init__(self, app, limit: int):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        total = 0
        overflow = False
        started = False
        replaced = False

        async def limited_receive():
            nonlocal total, overflow
            if overflow:
                raise _BodyLimitExceeded()
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self.limit:
                    overflow = True
                    raise _BodyLimitExceeded()
            return message

        async def reject():
            nonlocal replaced
            request_id = scope.get("state", {}).get("request_id", "") or uuid.uuid4().hex
            response = JSONResponse(status_code=413, content={"error": {
                "message": "请求体过大", "type": "invalid_request_error",
                "code": "request_too_large", "request_id": request_id,
            }}, headers={"X-Request-Id": request_id})
            await response(scope, receive, send)
            replaced = True

        async def limited_send(message):
            nonlocal started
            if overflow:
                if not started and not replaced:
                    await reject()
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, limited_send)
        except Exception:
            if not overflow or started:
                raise
        if overflow and not started and not replaced:
            await reject()


def start_usage_cleaner(store: Store, logger: logging.Logger, *,
                        stop_event: threading.Event | None = None) -> threading.Thread:
    """后台线程：每 6 小时按 usage_retain_days 清理一次历史用量。

    保留天数改成 0 时线程继续活着但不删数据，所以改设置无需重启。
    """
    stop = stop_event if stop_event is not None else threading.Event()

    def _run() -> None:
        while not stop.wait(USAGE_CLEAN_INTERVAL):
            try:
                retain = int(store.get_setting("usage_retain_days", "0") or 0)
                if retain > 0:
                    removed = store.prune_usage(retain)
                    if removed:
                        logger.info("用量清理：删除 %s 条超过 %s 天的记录", removed, retain)
            except Exception as exc:  # noqa: BLE001
                logger.warning("用量清理失败: %s", exc)

    th = threading.Thread(target=_run, name="usage-cleaner", daemon=True)
    th.start()
    return th


SESSION_CLEAN_INTERVAL = 20 * 60


def start_session_cleaner(registry: ProviderRegistry, logger: logging.Logger,
                          interval: float = SESSION_CLEAN_INTERVAL, *,
                          stop_event: threading.Event | None = None) -> threading.Thread:
    """后台线程：定期让各账号客户端清理上游已废弃的会话。

    只调用实现了 cleanup_stale_sessions 的客户端（目前是 DeepSeek），
    其它 provider 直接跳过；单个账号失败只记 warning，不影响其它账号。
    """
    stop = stop_event if stop_event is not None else threading.Event()

    def _run() -> None:
        while not stop.wait(interval):
            try:
                for ac in registry.all_accounts():
                    if stop.is_set():
                        break
                    client = getattr(ac, "client", None)
                    cleanup = getattr(client, "cleanup_stale_sessions", None)
                    if not callable(cleanup):
                        continue
                    try:
                        cleanup()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("会话清理失败（账号 %s）: %s",
                                       ac.account.get("name") or ac.account.get("id"), exc)
            except Exception as exc:  # noqa: BLE001
                logger.warning("会话清理线程异常: %s", exc)

    th = threading.Thread(target=_run, name="session-cleaner", daemon=True)
    th.start()
    return th


def _prewarm_relays(store, logger, stop_event) -> None:
    from .qwen_relay import RelayManager

    try:
        for account in store.list_accounts("qwen"):
            if stop_event.is_set():
                break
            if not (account.get("enabled") and (account.get("auth_token") or "").strip()):
                continue
            try:
                RelayManager(str(account["id"]), logger).ensure(
                    timeout=90, quiet=True, stop_event=stop_event)
            except Exception as exc:  # noqa: BLE001
                if not stop_event.is_set():
                    logger.info("千问中继预热失败: %s", type(exc).__name__)
    except Exception as exc:  # noqa: BLE001
        logger.info("千问中继预热跳过: %s", type(exc).__name__)


def shutdown_app(app: FastAPI) -> None:
    """Stop owned background work before checkpointing the original connection."""
    state = app.state
    with state.shutdown_lock:
        if state.closed:
            return
        state.ready = False
        state.stop_event.set()
        monitor = getattr(state, "health_monitor", None)
        if monitor is not None:
            monitor.stop()
        threads = list(state.background_threads)
        monitor_thread = getattr(monitor, "_thread", None)
        if monitor_thread is not None:
            threads.append(monitor_thread)
        for thread in threads:
            if thread is not threading.current_thread():
                # An in-flight upstream cleanup must finish before Store.close;
                # idle loops wake immediately through their shared stop event.
                thread.join()
        if state.manage_store:
            try:
                from .qwen_relay import stop_all_relays

                results = stop_all_relays()
                if results and not all(results.values()):
                    state.logger.warning("部分中继未确认退出，保留状态供后续恢复")
            finally:
                from .bootstrap import shutdown_ready

                shutdown_ready(store=state.store, logger=state.logger)
        state.closed = True


@asynccontextmanager
async def _app_lifespan(app: FastAPI):
    state = app.state
    try:
        if state.start_background:
            for start, arguments in (
                (start_usage_cleaner, (state.store, state.logger)),
                (start_session_cleaner, (state.registry, state.logger)),
            ):
                state.background_threads.append(start(*arguments, stop_event=state.stop_event))
            try:
                from .qwen_relay import start_memory_guard

                guard = start_memory_guard(state.store, state.logger, stop_event=state.stop_event)
                if guard is not None:
                    state.background_threads.append(guard)
            except Exception as exc:  # noqa: BLE001
                state.logger.warning("内存看护启动失败: %s", type(exc).__name__)
            if not state.headless:
                monitor = HealthMonitor(state.store, state.logger)
                state.health_monitor = monitor
                monitor.start()
            if getattr(state, "prewarm_relays", False):
                prewarm = threading.Thread(target=_prewarm_relays,
                    args=(state.store, state.logger, state.stop_event),
                    name="qwen-prewarm", daemon=True)
                state.background_threads.append(prewarm)
                prewarm.start()
        state.ready = True
        yield
    finally:
        state.ready = False
        await asyncio.to_thread(shutdown_app, app)


def build_app(
    store: Store,
    registry: ProviderRegistry,
    logger: logging.Logger,
    *,
    headless: bool = False,
    internal_token: str = "",
) -> FastAPI:
    if headless and not str(internal_token or "").strip():
        raise ValueError("headless 模式必须提供 internal_token（WAPI_INTERNAL_TOKEN）")
    app = FastAPI(title="webai2api", version=__version__, lifespan=_app_lifespan)
    app.state.store = store
    app.state.registry = registry
    app.state.logger = logger
    app.state.headless = headless
    app.state.instance_id = uuid.uuid4().hex
    app.state.ready = False
    app.state.closed = False
    app.state.stop_event = threading.Event()
    app.state.shutdown_lock = threading.RLock()
    app.state.background_threads = []
    app.state.start_background = False
    app.state.manage_store = False
    app.state.shutdown_callback = None
    # 模型发现器：绑定 Store 并注册（外置清单的「刷新模型」用）
    try:
        from .model_discovery import bind_store, register_all
        bind_store(store)
        register_all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("模型发现器注册失败（不影响主流程）: %s", exc)
    login_mgr = LoginManager(store, registry, logger)
    if internal_token:
        # Magpie 插件通过这个 key 访问 /v1；随机 token，仅存本地 DB。
        store.ensure_internal_key(internal_token)
        from .internal_api import create_internal_router
        app.include_router(
            create_internal_router(store, registry, login_mgr, logger, internal_token)
        )
    recent_errors: list[dict] = []
    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        request_id = getattr(request.state, "request_id", "") or uuid.uuid4().hex
        logger.error("未处理异常 request_id=%s %s %s", request_id, request.method, request.url.path, exc_info=True)
        recent_errors.append({
            "ts": time.time(),
            "method": request.method,
            "path": request.url.path,
            "error": type(exc).__name__,
            "request_id": request_id,
        })
        del recent_errors[:-20]
        return JSONResponse(
            status_code=500,
            content={"error": {
                "message": "服务内部错误，请凭 request_id 查看日志",
                "type": "internal_error",
                "code": "internal_error",
                "request_id": request_id,
            }},
            headers={"X-Request-Id": request_id},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/admin/api"):
            return JSONResponse(
                status_code=exc.status_code,
                content={"ok": False, "error": str(exc.detail)},
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"message": str(exc.detail), "type": "http_error"}},
        )

    app.state.recent_errors = recent_errors

    def _is_local_client(host: str) -> bool:
        """归一化本机判断：覆盖 IPv4-mapped IPv6（::ffff:127.0.0.1）等形态。"""
        import ipaddress

        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return host == "localhost"
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_loopback

    @app.middleware("http")
    async def _guard_admin(request: Request, call_next):
        # 面板只允许本机访问：经由隧道 / 反代进来的请求一律拒绝，
        # 避免把管理界面暴露到公网（API Key 网关本身仍可访问）。
        path = request.url.path
        client = request.client.host if request.client else ""
        if path.startswith("/internal") and not _is_local_client(client):
            return JSONResponse(status_code=403, content={"error": {
                "message": "internal 仅允许本机访问", "type": "permission_error",
                "code": "permission_error"}})
        if path == "/admin" or path.startswith("/admin/"):
            via_proxy = bool(
                request.headers.get("cf-connecting-ip")
                or request.headers.get("cf-ray")
                or request.headers.get("x-forwarded-for")
            )
            from urllib.parse import urlsplit

            def local_origin(value: str, *, referer: bool = False):
                if not value or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
                    return None
                try:
                    parsed = urlsplit(value)
                    if (parsed.scheme not in ("http", "https")
                            or parsed.hostname not in ("127.0.0.1", "::1", "localhost")
                            or parsed.username is not None or parsed.password is not None
                            or parsed.fragment
                            or (not referer and (parsed.path not in ("", "/") or parsed.query))):
                        return None
                    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
                    return (parsed.scheme, parsed.hostname, port) if port else None
                except ValueError:
                    return None

            target = local_origin(f"{request.url.scheme}://{request.headers.get('host', '')}")
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            bad_source = (
                (origin is not None and local_origin(origin) != target)
                or (referer is not None and local_origin(referer, referer=True) != target)
            )
            fetch_site = request.headers.get("sec-fetch-site", "").lower()
            browser_request = any(h in request.headers for h in (
                "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"
            ))
            unverified_browser_write = (
                request.method not in ("GET", "HEAD", "OPTIONS")
                and browser_request and origin is None and referer is None
            )
            if (via_proxy or not _is_local_client(client) or target is None
                    or bad_source or fetch_site not in ("", "same-origin", "none")
                    or unverified_browser_write):
                return JSONResponse(
                    status_code=403,
                    content={"error": {"message": "管理面板仅允许本机访问",
                                       "type": "permission_error", "code": "permission_error"}},
                )
        return await call_next(request)

    @app.middleware("http")
    async def _request_id(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response

    app.add_middleware(_BodySizeLimit, limit=MAX_BODY_BYTES)
    app.include_router(create_gateway_router(store, registry, logger))
    if not headless:
        app.include_router(create_admin_router(store, registry, login_mgr, logger))
        from .system_api import create_system_router
        app.include_router(create_system_router(store, logger))

    @app.post("/internal/shutdown")
    async def _shutdown(request: Request):
        import hmac

        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {internal_token}"
        if (not internal_token or not hmac.compare_digest(
                supplied.encode("utf-8"), expected.encode("utf-8"))):
            return JSONResponse(status_code=401, content={"error": "unauthorized"})
        instance = request.headers.get("x-webai2api-instance", "")
        if not hmac.compare_digest(instance.encode("utf-8"), app.state.instance_id.encode("utf-8")):
            return JSONResponse(status_code=409, content={"error": "instance_mismatch"})
        callback = app.state.shutdown_callback
        if not callable(callback):
            return JSONResponse(status_code=503, content={"error": "shutdown_unavailable"})
        callback()
        return {"ok": True}

    @app.get("/health")
    async def health():
        from .internal_api import STARTED_AT

        acs = registry.available()
        # 按可服务口径统计：available() 含冷却/坏号，全池冷却时若只看总数
        # 会假报健康（2026-11-02 复审）
        ready = sum(1 for c in acs if c.healthy())
        return {
            # 账号池全空或全冷却时降级为 degraded：监控/脚本不能只看 200 就当服务可用
            "status": "ok" if ready else "degraded",
            "version": __version__,
            "ready": app.state.ready,
            "instance_id": app.state.instance_id,
            "protocol_version": 1,
            "accounts_available": ready,
            # 插件靠它识别 sidecar 重启（登录会话会随进程丢失）
            "started_at": STARTED_AT,
        }

    # 面板静态页（2026-10-28 用户拍板：lite 面板冻结退役，只有开发端 index.html）
    if not headless:
        @app.get("/admin")
        async def admin_index():
            panel = "index.html"
            idx = WEB_DIR / panel
            if not idx.exists():
                return JSONResponse(status_code=404, content={"error": "面板文件缺失"})
            return FileResponse(
                idx,
                headers={"Cache-Control": "no-store, must-revalidate"},
            )

        if WEB_DIR.exists():
            class _NoCacheStatic(StaticFiles):
                async def get_response(self, path, scope):
                    resp = await super().get_response(path, scope)
                    resp.headers["Cache-Control"] = "no-cache, must-revalidate"
                    return resp
            app.mount("/admin/static", _NoCacheStatic(directory=str(WEB_DIR)), name="static")

    return app


def create_default_app(*, headless: bool = False, internal_token: str = "",
                       store: Store | None = None) -> FastAPI:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    )
    logger = logging.getLogger("webai2api")
    from .bootstrap import ensure_ready

    store = ensure_ready(store=store, logger=logger)
    try:
        if not store.get_setting("deepseek_wasm_path", ""):
            store.set_setting("deepseek_wasm_path", default_wasm_path())
        registry = ProviderRegistry(store, logging.getLogger("webai2api.providers"))
        try:
            retain = int(store.get_setting("usage_retain_days", "0") or 0)
            if retain > 0:
                store.prune_usage(retain)
        except Exception as exc:  # noqa: BLE001
            logger.warning("用量清理失败: %s", type(exc).__name__)
        app = build_app(store, registry, logger, headless=headless, internal_token=internal_token)
        app.state.start_background = True
        app.state.manage_store = True
        logger.info("webai2api %s 初始化完成，数据库: %s", __version__, store.db_path)
        return app
    except BaseException:
        from .bootstrap import shutdown_ready

        shutdown_ready(store=store, logger=logger)
        raise
