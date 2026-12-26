"""python -m webai2api 入口。"""
from __future__ import annotations

import argparse
import sys


def _force_utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> None:
    _force_utf8()
    parser = argparse.ArgumentParser(description="webai2api —— 网页版 AI 反代为 OpenAI 兼容 API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8800)
    parser.add_argument("--reload", action="store_true", help="开发模式热重载")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="无面板/托盘/浏览器（Magpie 插件 sidecar）",
    )
    args = parser.parse_args()

    import uvicorn

    if args.reload:
        uvicorn.run("webai2api.app:create_default_app", factory=True,
                    host=args.host, port=args.port, reload=True)
    else:
        from .app import create_default_app, shutdown_app
        from .bootstrap import ensure_ready, shutdown_ready
        from .internal_token import resolve

        app = None
        try:
            store = ensure_ready()
            app = create_default_app(headless=args.headless, internal_token=resolve() if args.headless else "", store=store)
            server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port))
            app.state.shutdown_callback = lambda: setattr(server, "should_exit", True)
            server.run()
        finally:
            try:
                if app is not None:
                    shutdown_app(app)
            finally:
                shutdown_ready()


if __name__ == "__main__":
    main()
