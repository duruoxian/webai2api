"""exe 入口：启动 webai2api 服务，后台常驻 + 系统托盘。

- 服务（uvicorn）跑在后台线程；
- 主线程跑系统托盘（pystray），面板用系统默认浏览器打开——不加载
  pywebview/WebView2 主窗口，省内存、启动更快；
- --background：静默启动（开机自启用），只驻托盘、不弹浏览器；
- 登录抓凭证 / 千问中继仍按需启动各自的 WebView2 子进程，不受影响。
"""
from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time

HOST = "127.0.0.1"


def _default_port() -> int:
    raw = os.environ.get("WEBAI2API_PORT")
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            # import 期执行：非法配置直接崩会连报错机会都没有
            print(f"WEBAI2API_PORT={raw!r} 不是合法端口，回退 8800", file=sys.stderr)
    return 8800


DEFAULT_PORT = _default_port()
WINDOW_TITLE = "webai2api 控制台"
APP_ICON_NAME = "webai2api.ico"


def _run_helper_mode(argv: list[str]) -> bool:
    """子进程入口分派：--login / --relay-qwen / --relay-yuanbao。

    命中返回 True（调用方直接 return，不再启动主服务）；未命中返回 False。
    独立成函数便于测试默认命令路径（manager._helper_cmd 拼出的 flag 必须
    在这里有对应分支）。
    """
    if len(argv) >= 3 and argv[1] == "--login":
        from webai2api.login_webview import run_webview_login

        run_webview_login(argv[2])
        return True

    if len(argv) >= 3 and argv[1] == "--relay-qwen":
        from webai2api.qwen_relay import run_qwen_relay

        run_qwen_relay(argv[2], quiet="--quiet" in argv[3:])
        return True

    if len(argv) >= 3 and argv[1] == "--relay-yuanbao":
        from webai2api.yuanbao_relay import run_yuanbao_relay

        run_yuanbao_relay(argv[2])
        return True

    return False


def _graceful_exit(server=None, worker=None, app=None) -> bool:
    """Signal the existing server, join it, then close its original resources."""
    if app is not None:
        app.state.stop_event.set()
    if server is not None:
        server.should_exit = True
    if worker is not None and worker is not threading.current_thread():
        worker.join()
        if worker.is_alive():
            return False
    if app is not None:
        from webai2api.app import shutdown_app

        shutdown_app(app)
    return True


def _find_free_port(preferred: int) -> int:
    """优先用 preferred，被占用则往上找一个空闲端口。"""
    for port in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((HOST, port))
                return port
            except OSError:
                continue
    # 极端情况：让系统分配
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def _wait_port(port: "int | dict", timeout: float = 20.0) -> bool:
    """Require HTTP readiness from this app instance, not just an open TCP port."""
    import http.client
    import json

    if not isinstance(port, dict) or not port.get("instance_id"):
        return False  # Without an expected identity, readiness cannot be proven.
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        stopped = port.get("stopped")
        if port.get("failed") or (stopped is not None and stopped.is_set()):
            return False
        connection = http.client.HTTPConnection(HOST, port["port"], timeout=0.5)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            raw = response.read(65537)
            health = json.loads(raw) if len(raw) <= 65536 else {}
            if (response.status == 200 and isinstance(health, dict)
                    and health.get("ready") is True
                    and health.get("instance_id") == port["instance_id"]
                    and not port.get("failed")
                    and not (stopped is not None and stopped.is_set())):
                port["ready"] = True
                return True
        except Exception:  # noqa: BLE001
            pass
        finally:
            connection.close()
        time.sleep(0.2)
    return False


def _open_log(log_dir: str):
    """尝试在 log_dir 写日志；无权限时回退到用户数据目录。

    exe 被装进 Program Files 等普通权限写不了的目录时，必须回退到
    数据目录，否则启动第一步就 PermissionError。
    """
    candidates = [log_dir]
    try:
        from webai2api.paths import user_data_dir as _ud
        candidates.append(str(_ud()))
    except Exception:
        pass
    candidates.append(os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "webai2api"))
    from logging.handlers import RotatingFileHandler

    last_exc = None
    for d in candidates:
        try:
            os.makedirs(d, exist_ok=True)
            # 轮转：10MB × 3 份备份。此前用裸 open 无上限，一周就 45MB。
            return RotatingFileHandler(
                os.path.join(d, "webai2api.log"), maxBytes=10 * 1024 * 1024,
                backupCount=3, encoding="utf-8")
        except OSError as exc:
            last_exc = exc
    raise last_exc  # type: ignore[misc]


def _install_frozen_excepthook() -> None:
    """窗口版 exe 的未捕获异常：写日志后退出，不再弹 traceback 对话框。"""
    if not getattr(sys, "frozen", False):
        return

    def _hook(exc_type, exc, tb):
        try:
            import traceback

            logging.getLogger("webai2api").error(
                "未捕获异常: %s",
                "".join(traceback.format_exception(exc_type, exc, tb)))
        except Exception:  # noqa: BLE001
            pass
        # Returning from the top-level hook lets Python exit normally (status 1)
        # after main's finally block; never bypass lifespan/Store/lock cleanup.

    sys.excepthook = _hook


def _run_server(app, holder: dict, fixed_port: int, logger) -> None:
    import asyncio
    import uvicorn

    port = holder["port"]
    try:
        for attempt in range(4):
            if holder["stop"].is_set():
                return
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                # Bind before ASGI lifespan starts: a port race must not shut
                # down the app's Store/background lifecycle before a retry.
                listener.bind((HOST, port))
                listener.listen(2048)
                listener.setblocking(False)
            except OSError as exc:
                listener.close()
                if fixed_port or attempt == 3:
                    holder["failed"] = f"端口 {port} 绑定失败: {type(exc).__name__}"
                    return
                port = _find_free_port(port + 1)
                holder["port"] = port
                continue
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                server = uvicorn.Server(uvicorn.Config(
                    app, host=HOST, port=port, log_level="info", loop="asyncio",
                    timeout_graceful_shutdown=30,
                ))
                holder["server"] = server
                if holder["stop"].is_set():
                    server.should_exit = True
                loop.run_until_complete(server.serve(sockets=[listener]))
                if not server.started:
                    holder["failed"] = "HTTP 服务未完成启动"
                return
            finally:
                listener.close()
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
                loop.close()
    except BaseException as exc:
        logger.error("服务启动/运行异常: %s", type(exc).__name__, exc_info=True)
        holder["failed"] = f"服务异常: {type(exc).__name__}"
    finally:
        holder["stop"].set()
        holder["stopped"].set()


def _desktop_tray(app, admin_url: str, base_url: str, holder: dict, logger) -> bool:
    """Keep the Windows tray on the main thread, with an explicit stop hook."""
    if os.name != "nt":
        return False
    if str(app.state.store.get_setting("tray_enabled", "true")).strip().lower() in (
            "0", "false", "no", "off"):
        return False
    from webai2api.tray import _build_icon

    icon = _build_icon(admin_url, base_url, logger)

    def _stop_icon():
        holder["stop"].wait()
        try:
            icon.stop()
        except Exception:  # noqa: BLE001
            pass

    watcher = threading.Thread(target=_stop_icon, name="tray-stop", daemon=True)
    watcher.start()
    try:
        icon.run()
        return True
    finally:
        holder["stop"].set()
        icon.stop()
        watcher.join()


def _default_log_dir(argv: list[str]) -> str:
    """日志目录：源码运行用仓库根；冻结后桌面窗口版沿用 exe 同级。

    ``--headless``（Magpie 插件）与 ``--login`` / ``--relay-*`` 子进程的 exe
    装在插件严格校验的 sidecar 缓存里，不能往那里写 ``webai2api.log*``——
    多出日志文件会让缓存校验（文件集合）失败，插件会把整份缓存删掉重下。
    这些模式改用 ``platform.paths.log_dir()``（遵循 ``WAPI_DATA_DIR``，落到
    ``<data>/logs``；未设置时按平台落 ``%LOCALAPPDATA%/webai2api/logs``）。
    """
    if not getattr(sys, "frozen", False):
        return os.path.dirname(__file__)
    args = list(argv[1:])
    helper = bool(args) and args[0] in ("--login", "--relay-qwen", "--relay-yuanbao")
    if "--headless" in args or helper:
        try:
            from webai2api.platform import paths as platform_paths

            return str(platform_paths.log_dir())
        except Exception:  # noqa: BLE001
            pass
    return os.path.dirname(sys.executable)


def main() -> None:
    log_dir = _default_log_dir(sys.argv)
    # windowed exe 下 sys.stdout/stderr 为 None，会让 uvicorn / logging 报错。
    log_handler = _open_log(log_dir)
    log_path = log_handler.baseFilename
    log_dir = os.path.dirname(log_path)
    _install_frozen_excepthook()

    class _LogSink:
        """windowed exe 的 stdout/stderr 兜底：把 print 写进**轮转 handler**
        的当前流，而不是再开一个常驻句柄——两个句柄同时持有日志文件时
        Windows 不允许重命名，doRollover 永远 PermissionError，maxBytes
        形同虚设、日志无限增长（2026-11-01 审计）。走 handler 流则轮转后
        自动跟进新文件。

        线程纪律：绝不能调 handler.emit/handler.flush（它们要拿 logging
        的不可重入锁）——若某线程正持锁 emit 时往 stderr print，write()
        里再 acquire 同一把锁就是同线程自死锁，此后所有日志永久阻塞
        （冻结 exe 实测：进程停在初始化后一行日志都出不来）。只写底层
        stream + stream.flush，另用标志位防多线程/重入交错。"""

        def __init__(self, handler):
            self._h = handler
            self._busy = False
            self._lk = threading.Lock()

        def write(self, s):
            if not s or not s.strip():
                return
            with self._lk:
                if self._busy:
                    return
                self._busy = True
            try:
                st = self._h.stream
                if st is not None and not st.closed:
                    st.write(s if s.endswith("\n") else s + "\n")
                    st.flush()
            except Exception:
                pass
            finally:
                self._busy = False

        def flush(self):
            try:
                st = self._h.stream
                if st is not None and not st.closed:
                    st.flush()
            except Exception:
                pass

        def isatty(self):
            return False

    if sys.stdout is None:
        sys.stdout = _LogSink(log_handler)
    if sys.stderr is None:
        sys.stderr = _LogSink(log_handler)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [log_handler]

    # 静默后台模式（开机自启用）：只驻托盘，不弹浏览器
    BACKGROUND = "--background" in sys.argv[1:]

    # Magpie 插件模式：无托盘、无面板、无浏览器，只提供网关与内部接口。
    _args = sys.argv[1:]

    def _arg_value(name: str) -> str:
        for _i, _a in enumerate(_args):
            if _a == name and _i + 1 < len(_args):
                return _args[_i + 1]
            if _a.startswith(name + "="):
                return _a.split("=", 1)[1]
        return ""

    HEADLESS = "--headless" in _args
    _port_arg = _arg_value("--port")
    FIXED_PORT = int(_port_arg) if _port_arg.isdigit() else 0
    INTERNAL_TOKEN = os.environ.get("WAPI_INTERNAL_TOKEN", "").strip()
    # 内置浏览器登录辅助模式：<exe> --login <account_id>
    # 千问浏览器会话中继：<exe> --relay-qwen <account_id> [--quiet]
    # 元宝浏览器会话中继：<exe> --relay-yuanbao <account_id> [--quiet]
    if _run_helper_mode(sys.argv):
        return

    logger = logging.getLogger("webai2api")
    from webai2api.app import create_default_app
    from webai2api.bootstrap import ensure_ready, shutdown_ready
    from webai2api.paths import user_data_dir

    app = None
    worker = None
    holder = {"port": FIXED_PORT or _find_free_port(DEFAULT_PORT),
              "ready": False, "failed": "", "stop": threading.Event(),
              "stopped": threading.Event()}
    published = None
    old_sigterm = None
    try:
        if (store := _acquire_or_exit(ensure_ready, HEADLESS, BACKGROUND, logger)) is None: return
        if not INTERNAL_TOKEN:
            from webai2api.internal_token import resolve

            INTERNAL_TOKEN = resolve()
        port_path = user_data_dir() / "current_port.txt"
        # The startup gate owns this data directory; stale publication must not
        # survive a failed restart. Never touch another data directory's file.
        port_path.unlink(missing_ok=True)
        app = create_default_app(headless=HEADLESS, internal_token=INTERNAL_TOKEN, store=store)
        app.state.prewarm_relays = not HEADLESS

        def _request_stop():
            holder["shutdown_requested"] = True
            holder["stop"].set()
            server = holder.get("server")
            if server is not None:
                server.should_exit = True

        app.state.shutdown_callback = _request_stop
        holder["instance_id"] = app.state.instance_id
        worker = threading.Thread(target=_run_server,
            args=(app, holder, FIXED_PORT, logger), name="uvicorn", daemon=True)
        worker.start()
        http_ready = _wait_port(holder)
        # Authenticated HTTP stop may beat our private readiness poll. It is a
        # normal cancellation, not a startup failure or permission to publish.
        if holder.get("shutdown_requested") and not holder.get("failed"):
            logger.info("收到已验证退出请求，服务关闭")
            return
        if not http_ready or holder.get("failed"):
            logger.error("服务未就绪: %s", holder.get("failed") or "HTTP 就绪超时")
            raise SystemExit(1)
        port = holder["port"]
        base_url = f"http://{HOST}:{port}/v1"
        admin_url = f"http://{HOST}:{port}/admin"
        text = f"{port}\n{base_url}\n"
        port_path.write_text(text, encoding="utf-8")
        try:
            os.chmod(port_path, 0o600)
        except OSError:
            pass
        published = (port_path, text)
        logger.info("服务地址 %s", base_url)

        import signal

        def _term(signum, frame):
            raise SystemExit(0)

        if threading.current_thread() is threading.main_thread():
            old_sigterm = signal.signal(signal.SIGTERM, _term)
        if not HEADLESS:
            try:
                if not BACKGROUND:
                    import webbrowser

                    try:
                        webbrowser.open(admin_url)
                    except Exception:  # noqa: BLE001
                        pass
                if _desktop_tray(app, admin_url, base_url, holder, logger):
                    return
            except Exception as exc:  # noqa: BLE001
                logger.warning("托盘未启用/不可用: %s", type(exc).__name__)
        # No tray/headless: keep alive only while our server is actually alive.
        while not holder["stopped"].wait(1.0):
            pass
        if holder.get("failed"):
            raise SystemExit(1)
    except KeyboardInterrupt:
        logger.info("收到退出信号，服务关闭")
    finally:
        holder["stop"].set()
        if old_sigterm is not None:
            import signal

            signal.signal(signal.SIGTERM, old_sigterm)
        try:
            if published is not None:
                path, expected = published
                try:
                    if path.exists() and path.read_text(encoding="utf-8") == expected:
                        path.unlink()
                except OSError as exc:
                    logger.warning("清理端口发布失败: %s", type(exc).__name__)
            _graceful_exit(holder.get("server"), worker, app)
        finally:
            if published is not None or app is not None:
                shutdown_ready(logger=logger)


def _open_existing_panel(data_dir, logger) -> bool:
    """尝试探测已在运行的同数据目录实例，若就绪则打开其网页管理面板。"""
    import http.client
    import json
    import webbrowser

    port_file = data_dir / "current_port.txt"
    try:
        first_line = port_file.read_text(encoding="utf-8").splitlines()[0].strip()
        port = int(first_line)
    except Exception:  # noqa: BLE001
        return False
    conn = http.client.HTTPConnection(HOST, port, timeout=1.0)
    try:
        conn.request("GET", "/health")
        resp = conn.getresponse()
        raw = resp.read(65537)
        health = json.loads(raw) if len(raw) <= 65536 else {}
        if resp.status == 200 and isinstance(health, dict) and health.get("ready") is True:
            webbrowser.open(f"http://{HOST}:{port}/admin")
            return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("探测已有实例失败: %s", type(exc).__name__)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return False


def _acquire_or_exit(ensure_ready_fn, headless: bool, background: bool, logger):
    """处理同数据目录单实例冲突：桌面重复双击时拉起已有面板，否则安静退出码 2。"""
    try:
        return ensure_ready_fn(logger=logger)
    except RuntimeError as exc:
        if "同一数据目录" not in str(exc):
            raise
        if not headless and not background:
            from webai2api.paths import user_data_dir

            if _open_existing_panel(user_data_dir(), logger):
                logger.info("检测到已有运行实例，已打开现有网页管理面板")
                return None
        logger.warning("启动跳过（已有实例运行）: %s", exc)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()

