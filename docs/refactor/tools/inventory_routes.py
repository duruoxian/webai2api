"""路由账本盘查脚本（只读）：把 build_app 生成的 app.routes 全量列出并计数。

用法：
    .venv-p0/Scripts/python.exe docs/refactor/tools/inventory_routes.py

只做两件事：
1. 用临时目录里的空 DB 构建完整 app（headless=False）与 sidecar app（headless=True），
   枚举 app.routes 的 method/path/endpoint，输出 TSV + 分组计数；
2. 用进程内 TestClient 对若干路径做状态码冒烟（不监听端口，不碰 8800/8801）。
不写仓库内任何文件、不联网。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from webai2api.app import build_app  # noqa: E402
from webai2api.providers import ProviderRegistry  # noqa: E402
from webai2api.store import Store  # noqa: E402


def make_app(headless: bool, token: str):
    tmp = tempfile.mkdtemp(prefix="wapi-routes-")
    store = Store(Path(tmp) / "webai2api.db")
    logger = logging.getLogger("routes")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    registry = ProviderRegistry(store, logging.getLogger("routes.prov"))
    app = build_app(store, registry, logger, headless=headless, internal_token=token)
    return app, store


def rows(app):
    """递归展开：FastAPI 0.168 的 include_router 产生 _IncludedRouter（无 path，
    子路由在 .original_router.routes，path 已含 APIRouter 前缀）。"""
    out = []

    def walk(routes):
        for r in routes:
            orig = getattr(r, "original_router", None)
            if orig is not None:
                walk(orig.routes)
                continue
            path = getattr(r, "path", "")
            methods = sorted(getattr(r, "methods", None) or [])
            ep = getattr(r, "endpoint", None)
            name = getattr(ep, "__name__", type(r).__name__)
            mod = getattr(ep, "__module__", type(r).__module__)
            if not methods:
                out.append({"method": "MOUNT", "path": path, "endpoint": name, "module": mod,
                            "raw": type(r).__name__})
                continue
            for m in methods:
                if m in ("HEAD", "OPTIONS"):
                    continue
                out.append({"method": m, "path": path, "endpoint": name, "module": mod,
                            "raw": type(r).__name__})

    walk(app.routes)
    return out


def main() -> int:
    app, store = make_app(False, "routes-probe-token")
    full = rows(app)
    print("== headless=False 全部路由 ==")
    for i, r in enumerate(full, 1):
        print(f"{i}\t{r['method']}\t{r['path']}\t{r['endpoint']}\t{r['module']}")

    def count(pred):
        return len([r for r in full if pred(r)])

    groups = {
        "/v1": count(lambda r: r["path"].startswith("/v1/")),
        "/admin/api": count(lambda r: r["path"].startswith("/admin/api")),
        "/admin (页面+静态)": count(
            lambda r: r["path"] == "/admin" or r["path"].startswith("/admin/")
        ),
        "/health": count(lambda r: r["path"] == "/health"),
        "开箱文档路由 (/openapi.json,/docs,/redoc,/docs/oauth2-redirect)": count(
            lambda r: r["path"]
            in ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc")
        ),
    }
    print("\n== 分组计数 ==")
    for k, v in groups.items():
        print(f"{k}\t{v}")
    print(f"总计（含文档 4 条）\t{len(full)}")
    print(
        "总计（不含文档 4 条）\t"
        f"{len([r for r in full if r['path'] not in ('/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc')])}"
    )

    app_h, store_h = make_app(True, "routes-probe-token")
    hrows = rows(app_h)
    print("\n== headless=True（sidecar）路由 ==")
    for r in hrows:
        print(f"{r['method']}\t{r['path']}\t{r['endpoint']}")

    # 冒烟：TestClient 的 client host 是 "testclient"，面板中间件会拦 /admin*，
    # 这是预期行为之一，记录真实状态码。
    c = TestClient(app, base_url="http://127.0.0.1")
    probe = [
        ("get", "/health"),
        ("get", "/v1/models"),
        ("post", "/v1/chat/completions", {"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi"}]}),
        ("post", "/v1/messages", {"model": "deepseek-chat", "max_tokens": 8, "messages": [{"role": "user", "content": "hi"}]}),
        ("get", "/admin/api/state"),
        ("get", "/admin/api/system"),
        ("get", "/admin/api/providers"),
        ("get", "/admin/api/login/mode"),
        ("get", "/internal/accounts"),
        ("get", "/admin"),
    ]
    print("\n== TestClient 冒烟（无凭证）==")
    for item in probe:
        method, path = item[0], item[1]
        body = item[2] if len(item) > 2 else None
        kwargs = {"json": body} if body is not None else {}
        try:
            res = getattr(c, method)(path, **kwargs)
            text = res.text.replace("\n", " ")[:120]
            print(f"{method.upper()}\t{path}\t{res.status_code}\t{text}")
        except Exception as exc:  # noqa: BLE001
            print(f"{method.upper()}\t{path}\tEXC\t{type(exc).__name__}: {exc}")

    print("\n== 探测客户端 host（TestClient 默认值）==")

    @app.get("/__probe_host")
    async def _probe(request: Request):  # noqa: ANN001
        return {"client": getattr(request.client, "host", None),
                "host_header": request.headers.get("host")}

    res = c.get("/__probe_host")
    print("client_host\t", json.dumps(res.json(), ensure_ascii=False))

    print("\nDB:", store.db_path, "| sidecar DB:", store_h.db_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())