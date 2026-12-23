"""统计 build_app 实际注册的路由数（docs/refactor/01-contract.md 自检用）。

只读仓库源码；数据库与内部 key 落在临时目录，不碰 data/。
运行：
    .venv-p0/Scripts/python.exe docs/refactor/tools/count_routes.py
"""
from __future__ import annotations

import json
import logging
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from webai2api.app import build_app  # noqa: E402
from webai2api.providers import ProviderRegistry  # noqa: E402
from webai2api.store import Store  # noqa: E402


def _rows(app):
    """展开 app.routes；FastAPI 0.168 里 include_router 生成 _IncludedRouter，
    真实路径要用 effective_candidates() 递归取。"""
    out = []

    def walk(route):
        cand = getattr(route, "effective_candidates", None)
        if callable(cand):
            for sub in cand():
                walk(sub)
            return
        path = getattr(route, "path", None)
        if path is None:
            return
        methods = sorted(getattr(route, "methods", None) or [])
        out.append((path, ",".join(methods) or "-", type(route).__name__))

    for r in app.routes:
        walk(r)
    return out


def _build(headless: bool, tmp: Path, tag: str):
    store = Store(tmp / tag / "webai2api.db")
    logger = logging.getLogger(f"probe.routes.{tag}")
    registry = ProviderRegistry(store, logger)
    app = build_app(
        store,
        registry,
        logger,
        headless=headless,
        internal_token=f"sk-internal-{tag}-probe",
    )
    return app


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="wapi-routes-"))
    headless_app = _build(True, tmp, "headless")
    full_app = _build(False, tmp, "full")

    headless_rows = _rows(headless_app)
    full_rows = _rows(full_app)

    v1 = [r for r in full_rows if r[0].startswith("/v1")]
    print(f"tmp_dir={tmp}")
    print(f"headless_route_count={len(headless_rows)}")
    print(f"full_route_count={len(full_rows)}")
    print(f"full_v1_route_count={len(v1)}")
    print("v1_routes:")
    for path, methods, kind in v1:
        print(f"  {methods:12s} {path:28s} {kind}")
    print("gateway_documented_endpoints=3 (/v1/models, /v1/chat/completions, /v1/messages)")
    print(
        "match=",
        sorted(r[0] for r in v1)
        == ["/v1/chat/completions", "/v1/messages", "/v1/models"],
    )
    try:
        spec = full_app.openapi()
        print(f"openapi_paths={len(spec.get('paths') or {})}")
    except Exception as exc:  # noqa: BLE001
        print(f"openapi_paths=ERROR {type(exc).__name__}: {exc}")
    # 机器可读摘要（供人工粘贴到报告）
    print(
        "SUMMARY="
        + json.dumps(
            {
                "headless": len(headless_rows),
                "full": len(full_rows),
                "v1": sorted(r[0] for r in v1),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())