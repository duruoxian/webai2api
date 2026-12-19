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


def _graceful_exit() -> None:
    """退出前把 WAL 落盘，停掉千问中继，再结束进程。"""
    try:
        from webai2api.qwen_relay import stop_all_relays
        stop_all_relays()
    except Exception:
        pass
    try:
        from webai2api.paths import user_data_dir
        from webai2api.store import Store
        _st = Store(user_data_dir() / "webai2api.db")
        _st.checkpoint()
        _st.close()
    except Exception:
        pass
    os._exit(0)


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
    """轮询等待服务端口可连接。

    port 可传 dict（如 main 里的 port_holder）：每轮重读最新端口——
    绑定失败换端口重试后，主线程不能在死端口上白等满 timeout
    （2026-11-02 复审）。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        p = port["port"] if isinstance(port, dict) else port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex((HOST, p)) == 0:
                return True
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
        os._exit(1)

    sys.excepthook = _hook


def main() -> None:
    log_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(__file__)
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
    if HEADLESS and not INTERNAL_TOKEN:
        from webai2api.internal_token import resolve as _resolve_internal_token

        INTERNAL_TOKEN = _resolve_internal_token()

    # 内置浏览器登录辅助模式：<exe> --login <account_id>
    if len(sys.argv) >= 3 and sys.argv[1] == "--login":
        from webai2api.login_webview import run_webview_login

        run_webview_login(sys.argv[2])
        return

    # 千问浏览器会话中继：<exe> --relay-qwen <account_id> [--quiet]
    if len(sys.argv) >= 3 and sys.argv[1] == "--relay-qwen":
        from webai2api.qwen_relay import run_qwen_relay

        run_qwen_relay(sys.argv[2], quiet="--quiet" in sys.argv[3:])
        return

    logger = logging.getLogger("webai2api")

    # 单实例锁：同一个 data 目录只允许一个进程写库
    # （exe 装在 Program Files 时 log_dir 可能回退成数据目录，
    #   锁必须永远落在 user_data_dir，不能跟着 log_dir 走）
    from webai2api.paths import user_data_dir as _udd
    data_dir = str(_udd())
    os.makedirs(data_dir, exist_ok=True)
    lock_path = os.path.join(data_dir, "webai2api.lock")
    lock_file = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        logger.warning("检测到已有实例在运行，本进程退出")
        if not HEADLESS:
            try:
                import ctypes
                # 5 秒自动消失，避免阻塞第二个进程
                ctypes.windll.user32.MessageBoxTimeoutW(
                    0, "webai2api 已经在运行了。\n请从任务栏/托盘打开，或先退出旧实例。",
                    "webai2api", 0x40, 0, 5000,
                )
            except Exception:
                pass
        return

    port = FIXED_PORT or _find_free_port(DEFAULT_PORT)
    logger.info("启动 webai2api (frozen=%s) 端口=%s", getattr(sys, "frozen", False), port)

    from webai2api.app import create_default_app
    app = create_default_app(headless=HEADLESS, internal_token=INTERNAL_TOKEN)

    # 每日自动备份 + 启动时 WAL checkpoint
    try:
        from webai2api.store import Store
        from webai2api.paths import user_data_dir
        _st = Store(user_data_dir() / "webai2api.db")
        _st.checkpoint()
        _st.auto_backup()
    except Exception as exc:  # noqa: BLE001
        logger.warning("启动备份失败: %s", exc)

    if not HEADLESS:
        # 千问中继预热：启动即拉起已登录账号的隐藏中继，消掉首次请求约 15 秒冷启动。
        # headless 模式下不做预热——避免为每个账号拉起 WebView2 进程。
        try:
            import threading as _threading

            from webai2api.paths import user_data_dir
            from webai2api.qwen_relay import RelayManager
            from webai2api.store import Store

            def _prewarm_qwen_relays() -> None:
                try:
                    st = Store(user_data_dir() / "webai2api.db")
                    for acc in st.list_accounts("qwen"):
                        if not (acc.get("enabled")
                                and (acc.get("auth_token") or "").strip()):
                            continue
                        try:
                            RelayManager(str(acc["id"]), logger).ensure(
                                timeout=90, quiet=True)
                            logger.info("千问中继预热完成: %s", acc.get("name") or acc["id"])
                        except Exception as exc:  # noqa: BLE001
                            logger.info("千问中继预热失败(%s): %s",
                                        acc.get("name") or acc.get("id"), exc)
                except Exception as exc:  # noqa: BLE001
                    logger.info("千问中继预热跳过: %s", exc)

            _threading.Thread(target=_prewarm_qwen_relays,
                              name="qwen-prewarm", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            logger.warning("千问中继预热初始化失败: %s", exc)

    import asyncio

    import uvicorn

    # 端口可能因绑定竞态被 _run_server 换掉：URL/端口文件统一在服务就绪后写
    port_holder = {"port": port, "ready": False, "failed": ""}

    def _run_server() -> None:
        # TOCTOU 兜底：_find_free_port 探测与真正绑定之间端口可能被抢；
        # uvicorn 绑定失败会在事件循环里 SystemExit(1)，一并捕获换端口重试
        p = port_holder["port"]
        for _ in range(4):
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    uvicorn.Server(
                        uvicorn.Config(app, host=HOST, port=p,
                                       log_level="info", loop="asyncio")
                    ).serve()
                )
                return
            except (OSError, SystemExit) as exc:
                logger.error("端口 %s 绑定失败(%s)", p, exc)
                if FIXED_PORT:
                    # 插件模式端口是约定值，不能换端口让 Magpie 找不到；必须报错退出。
                    port_holder["failed"] = f"端口 {p} 绑定失败: {exc}"
                    return
                logger.error("尝试换端口")
                p = _find_free_port(p + 1)
                port_holder["port"] = p
            except Exception as exc:  # noqa: BLE001
                logger.error("服务启动异常: %s", exc, exc_info=True)
                port_holder["failed"] = str(exc)
                return
            finally:
                loop.close()

    threading.Thread(target=_run_server, name="uvicorn", daemon=True).start()

    if port_holder.get("failed"):
        logger.error("服务无法启动: %s", port_holder["failed"])
        if HEADLESS:
            os._exit(1)
        return
    if not _wait_port(port_holder):
        logger.error("服务在超时时间内未就绪")
        if HEADLESS:
            os._exit(1)

    port = port_holder["port"]
    base_url = f"http://{HOST}:{port}/v1"
    admin_url = f"http://{HOST}:{port}/admin"
    logger.info("服务地址 %s", base_url)

    # 端口文件写进隔离的数据目录，避免多个 WAPI_DATA_DIR 实例互相覆盖。
    try:
        with open(os.path.join(data_dir, "current_port.txt"), "w", encoding="utf-8") as f:
            f.write(f"{port}\n{base_url}\n")
    except Exception:
        pass

    # 纯后台常驻：面板用系统浏览器打开（不再创建 pywebview/WebView2 主窗口），
    # 主线程跑托盘。--background 静默启动时连浏览器都不弹。
    if HEADLESS:
        # 插件模式：没有面板/托盘/浏览器，主线程只负责保活。
        logger.info("headless 模式运行（Magpie 插件 sidecar），无面板、无托盘")
        while True:
            time.sleep(3600)

    try:
        from webai2api.tray import run_tray

        if not BACKGROUND:
            import webbrowser

            try:
                webbrowser.open(admin_url)
            except Exception:  # noqa: BLE001
                pass
        quit_requested = run_tray(admin_url, base_url, logger)
        if not quit_requested:
            # 托盘被禁用或不可用：服务必须继续常驻，不能被误退出
            logger.info("托盘未启用/不可用，服务后台常驻")
            while True:
                time.sleep(3600)
    except Exception as exc:  # noqa: BLE001
        logger.error("托盘主循环异常: %s", exc, exc_info=True)
        while True:
            time.sleep(3600)

    # 用户点托盘「退出」→ 落盘退出
    logger.info("托盘退出，服务关闭")
    _graceful_exit()


if __name__ == "__main__":
    main()

