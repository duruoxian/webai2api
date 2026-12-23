"""表格↔运行时对齐校验（只读）：把 docs/refactor/02-routes.md 第 2 节的
（方法, 路径）逐行抽出，与 build_app 实际注册的路由集合求差集。

用法：
    .venv-p0/Scripts/python.exe -I docs/refactor/tools/verify_table.py
"""
from __future__ import annotations

import logging
import re
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from webai2api.app import build_app  # noqa: E402
from webai2api.providers import ProviderRegistry  # noqa: E402
from webai2api.store import Store  # noqa: E402

DOC = REPO / "docs" / "refactor" / "02-routes.md"
DOC_ROUTE = ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc")

ROW = re.compile(r"^\|\s*(\d+)\s*\|\s*(GET|POST|PUT|DELETE|MOUNT)\s*\|\s*`([^`]+)`")


def main() -> int:
    md = DOC.read_text(encoding="utf-8")
    sec = md.split("## 2.", 1)[1].split("## a)", 1)[0]
    tbl: set[tuple[str, str]] = set()
    n_rows = 0
    for line in sec.splitlines():
        m = ROW.match(line)
        if not m:
            continue
        n_rows += 1
        path = m.group(3)
        if path.endswith("/*"):
            path = path[:-2]
        tbl.add((m.group(2), path))

    tmp = tempfile.mkdtemp(prefix="wapi-verify-")
    store = Store(Path(tmp) / "webai2api.db")
    logger = logging.getLogger("verify")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    app = build_app(store, ProviderRegistry(store, logging.getLogger("verify.prov")),
                    logger, headless=False, internal_token="verify-token")

    got: set[tuple[str, str]] = set()

    def walk(routes):
        for r in routes:
            orig = getattr(r, "original_router", None)
            if orig is not None:
                walk(orig.routes)
                continue
            p = getattr(r, "path", "")
            ms = sorted(getattr(r, "methods", None) or [])
            if not ms:
                got.add(("MOUNT", p))
                continue
            for m in ms:
                if m in ("HEAD", "OPTIONS"):
                    continue
                got.add((m, p))

    walk(app.routes)
    got -= {("GET", p) for p in DOC_ROUTE}

    print(f"md 表格路由行：{n_rows}（去重后 {len(tbl)}）")
    print(f"运行时路由（已剔除 4 条框架文档）：{len(got)}")
    print("仅脚本有（表格漏写）：", sorted(got - tbl) or "无")
    print("仅表格有（脚本无此路由）：", sorted(tbl - got) or "无")
    ok = (got == tbl) and n_rows == len(tbl) == len(got)
    print("对齐结果：", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())