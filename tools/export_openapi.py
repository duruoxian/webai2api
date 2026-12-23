#!/usr/bin/env python
"""从 FastAPI 应用导出机器可读契约（OpenAPI JSON）+ 人工可读审计报告。

用法（仓库根）：
    .venv-p0/Scripts/python.exe tools/export_openapi.py \
        --json docs/refactor/openapi.json \
        --md docs/refactor/05-openapi.md

做四件事：
1. 用临时 SQLite 库构造 app（gateway / admin / system / internal 四个 router 全挂），
   不启动任何常驻服务、不访问网络；随后调用 app.openapi()。
2. 把 openapi 文档落到 JSON，并用 json.load 回读校验。
3. 遍历 app.routes，逐条记录 response_model 缺失、请求体裸 dict、文件:行。
4. 生成 Markdown 审计报告（计数、清单、命名冲突、TS 生成验证方法）。

只读源码：本脚本不修改 webai2api/ 下任何文件。
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 与 tests/conftest.py 一致：统一版本形态
os.environ.setdefault("WEBAI2API_EDITION", "pro")

# 请求体解析标记：命中任意一个即说明 handler 自己在读裸 body，没有 pydantic 模型
BODY_MARKERS = (
    "await request.json()",
    "request.json()",
    "_json(request)",
    "_body(request)",
    "await request.form()",
    "request.body()",
)

RESPONSE_KIND_MARKERS = (
    ("StreamingResponse", "SSE 流"),
    ("HTMLResponse", "HTML"),
    ("FileResponse", "文件"),
    ("JSONResponse", "JSONResponse"),
)


def build_app():
    """构造含 gateway/admin/system/internal 四个 router 的 app（离线、临时库）。"""
    import logging

    from webai2api.providers import ProviderRegistry
    from webai2api.store import Store

    # build_app 内部会启动 qwen_relay 的守护线程（扫 relay_state、本机 /health）。
    # 导出契约不需要它，替换为 no-op，避免留下后台线程（不改源码）。
    import webai2api.qwen_relay as qwen_relay

    qwen_relay.start_memory_guard = lambda *a, **kw: None  # type: ignore[assignment]

    from webai2api.app import build_app as _build_app

    tmpdir = Path(tempfile.mkdtemp(prefix="openapi-export-"))
    logger = logging.getLogger("openapi-export")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False

    store = Store(tmpdir / "webai2api.db")
    registry = ProviderRegistry(store, logger)
    # headless=False + internal_token 同时给：四个 router 全部挂载（app.py:199-203, 111-114）
    app = _build_app(store, registry, logger, headless=False,
                     internal_token="export-internal-token")
    return app


def _src_of(fn) -> str:
    try:
        return inspect.getsource(fn)
    except Exception:
        return ""


def _callees(fn) -> list:
    """handler 源码里调用到的同模块函数（含闭包 nonlocals）。

    gateway 的 `_chat_core` / admin 的 `_json` 都是 `create_*_router()` 里的
    闭包，不在 `__globals__`，必须从 closure 取。
    """
    src = _src_of(fn)
    glob = getattr(fn, "__globals__", {}) or {}
    try:
        closure = inspect.getclosurevars(fn).nonlocals
    except Exception:
        closure = {}
    out = []
    for name in sorted(set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", src))):
        callee = closure.get(name) or glob.get(name)
        if inspect.isfunction(callee):
            out.append(callee)
    return out


def _marker_evidence(fn, markers: tuple[str, ...],
                     depth: int = 2, seen: set[int] | None = None):
    """返回 (命中标记, 真正命中的函数)。下钻两层，覆盖「handler 只转调」的写法。"""
    seen = seen or set()
    if id(fn) in seen:
        return [], None
    seen.add(id(fn))
    src = _src_of(fn)
    hit = [m for m in markers if m in src]
    hit = [m for m in hit if not any(m != o and m in o for o in hit)]
    if hit:
        return hit, fn
    if depth <= 0:
        return [], None
    for callee in _callees(fn):
        got, owner = _marker_evidence(callee, markers, depth - 1, seen)
        if got:
            return got, owner
    return [], None


def _endpoint_info(route) -> dict[str, Any]:
    fn = route.endpoint
    code = getattr(fn, "__code__", None)
    try:
        file = inspect.getsourcefile(fn) or "?"
        file = str(Path(file).resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        file = "?"
    line = code.co_firstlineno if code else 0
    src = _src_of(fn)

    body_markers, body_owner = _marker_evidence(fn, BODY_MARKERS)
    body_via = ""
    if body_owner is not None and body_owner is not fn:
        body_via = getattr(body_owner, "__name__", "")

    # 响应类型：handler 自己 `return {...}` 的一定是隐式 JSON（优先，避免被 _error()
    # 这类错误分支的 JSONResponse 带偏）；否则看自身响应类；再否则看被调函数。
    if re.search(r"return\s*\{", src):
        resp_kinds = ["JSON 隐式"]
        resp_kinds += [label for marker, label in RESPONSE_KIND_MARKERS if marker in src]
        resp_kinds = list(dict.fromkeys(resp_kinds))
        resp_via = ""
    else:
        own = [label for marker, label in RESPONSE_KIND_MARKERS if marker in src]
        if own:
            resp_kinds, resp_via = own, ""
        else:
            resp_markers, resp_owner = _marker_evidence(
                fn, tuple(m for m, _ in RESPONSE_KIND_MARKERS))
            resp_via = ""
            if resp_owner is not None and resp_owner is not fn:
                resp_via = getattr(resp_owner, "__name__", "")
            resp_kinds = [label for marker, label in RESPONSE_KIND_MARKERS
                          if marker in resp_markers]

    # 查询/路径参数（非 Request/非 body 的参数）
    params = []
    for name, p in inspect.signature(fn).parameters.items():
        ann = p.annotation
        ann_name = getattr(ann, "__name__", str(ann))
        if name == "request" or ann_name == "Request":
            continue
        params.append({"name": name, "type": ann_name, "default": repr(p.default)})

    rc = getattr(route, "response_class", None)
    rc_name = getattr(rc, "__name__", None) if isinstance(rc, type) else None
    return {
        "file": file,
        "line": line,
        "body_markers": body_markers,
        "body_via": body_via,
        "response_kinds": resp_kinds,
        "response_via": resp_via,
        "response_model": getattr(route, "response_model", None),
        "response_class": rc_name,
        "params": params,
        "name": getattr(fn, "__name__", "?"),
    }


def _iter_api_routes(app):
    """展平路由树。

    FastAPI 0.168 起 `include_router` 生成的是 `_IncludedRouter`（懒展开），
    `app.routes` 里看不到叶子路由，必须递归 `effective_candidates()`。
    """
    from fastapi.routing import APIRoute

    stack = list(app.routes)
    while stack:
        route = stack.pop(0)
        if isinstance(route, APIRoute):
            yield route
            continue
        candidates = getattr(route, "effective_candidates", None)
        if callable(candidates):
            stack.extend(candidates())
            continue
        # 0.168 的叶子是 _EffectiveRouteContext（带 path/methods/endpoint 的 dataclass）
        if hasattr(route, "methods") and getattr(route, "endpoint", None) is not None:
            yield route
            continue
        children = getattr(route, "routes", None)
        if children:
            stack.extend(children)


def collect_routes(app) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for route in _iter_api_routes(app):
        info = _endpoint_info(route)
        path = getattr(route, "path", "") or ""
        for method in sorted(getattr(route, "methods", None) or ()):
            rows.append({
                "path": path,
                "method": method,
                "name": getattr(route, "name", "?"),
                "operation_id": (getattr(route, "operation_id", None)
                                 or getattr(route, "unique_id", "")),
                **info,
            })
    rows.sort(key=lambda r: (r["path"], r["method"]))
    return rows


def _return_keys(file: str, name: str, line: int) -> list[str]:
    """用 AST 提取 handler 里 `return {...}` 字面量的顶层键（机器真值，非猜测）。

    只认函数体顶层的 Return 节点（含 if 分支里的），不看被调函数的返回体。
    """
    import ast

    try:
        path = ROOT / file
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return []

    target = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            # 取与路由行最接近的同名函数（嵌套函数可能重名）
            if target is None or abs(node.lineno - line) < abs(target.lineno - line):
                target = node
    if target is None:
        return []

    keys: list[str] = []
    for node in ast.walk(target):
        if not isinstance(node, ast.Return) or not isinstance(node.value, ast.Dict):
            continue
        for k in node.value.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value not in keys:
                keys.append(k.value)
    return keys


def _camel(segment: str) -> str:
    segment = re.sub(r"[{}]", "", segment)
    parts = re.split(r"[^0-9a-zA-Z]+", segment)
    return "".join(p[:1].upper() + p[1:] for p in parts if p)


def suggest_model(path: str, method: str) -> str:
    """按路由路径给一个建议模型名（文档用，不写回源码）。"""
    base = path
    for prefix, tag in (("/admin/api", "Admin"), ("/internal", "Internal"),
                        ("/v1", "OpenAI")):
        if base.startswith(prefix):
            base = base[len(prefix):]
            break
    else:
        tag = "Root"
    name = "".join(_camel(s) for s in base.strip("/").split("/")) or "Root"
    verb = {"GET": "Get", "POST": "Post", "PUT": "Put", "DELETE": "Delete",
            "PATCH": "Patch"}.get(method, method.title())
    return f"{tag}{name}{verb}Response"


# 已人工核对过返回体的端点：字段来自源码 return 字典，逐条带证据行。
CURATED: dict[tuple[str, str], dict[str, Any]] = {
    ("GET", "/health"): {
        "model": "HealthResponse",
        "fields": "status: Literal['ok','degraded'], version: str, "
                  "accounts_available: int, started_at: float",
        "evidence": "webai2api/app.py:213-220",
    },
    ("GET", "/v1/models"): {
        "model": "ModelList",
        "fields": "object: Literal['list'], data: list[ModelCard{id, object, created, owned_by}]",
        "evidence": "webai2api/gateway.py:477",
    },
    ("POST", "/v1/chat/completions"): {
        "model": "ChatCompletion / ChatCompletionChunk(SSE)",
        "fields": "OpenAI 官方形状；非流式 JSON，流式 text/event-stream",
        "evidence": "webai2api/gateway.py:920-922 → _chat_core",
    },
    ("POST", "/v1/messages"): {
        "model": "AnthropicMessage / AnthropicStreamEvent(SSE)",
        "fields": "Anthropic Messages 形状，流式由 AnthropicStreamTranslator 产出",
        "evidence": "webai2api/gateway.py:925-940",
    },
    ("GET", "/admin/api/login/mode"): {
        "model": "AdminLoginModeResponse",
        "fields": "ok: bool, no_password: bool",
        "evidence": "webai2api/admin_api.py:180",
    },
    ("POST", "/admin/api/login"): {
        "model": "AdminLoginResponse",
        "fields": "ok: bool, token?: str, no_password: bool, default_password: bool, error?: str",
        "evidence": "webai2api/admin_api.py:204-213",
    },
    ("GET", "/admin/api/state"): {
        "model": "AdminStateResponse",
        "fields": "ok, range, version, accounts[], providers[], login{}, keys[], models[], "
                  "model_providers{}, usage{}, today{}, account_recent_errors[], cooldowns{}, "
                  "network{}, key_usage{}, recent[], recent_total, recent_limit, "
                  "recent_offset, settings{}",
        "evidence": "webai2api/admin_api.py:240-288",
    },
}


# FastAPI / Swagger 自带路由：不属于业务契约，统计时单列
BUILTIN_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def analyze(app, spec: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    schemas = spec.get("components", {}).get("schemas", {}) or {}
    spec_paths = set(spec.get("paths") or {})
    for r in rows:
        # 不在规范 paths 里的：/docs、/redoc、/openapi.json 等框架路由（include_in_schema=False）
        r["in_spec"] = r["path"] in spec_paths
        r["builtin"] = not r["in_spec"]
    ops = [r for r in rows if r["in_spec"]]

    missing_rm = [r for r in ops if not r["response_model"]]
    for r in missing_rm:
        r["return_keys"] = _return_keys(r["file"], r["name"], r["line"])
    raw_body = [r for r in ops if r["body_markers"]]

    # 路径+方法重复（后者被前者吞掉，属于真冲突）
    seen: dict[tuple[str, str], int] = {}
    for r in ops:
        k = (r["path"], r["method"])
        seen[k] = seen.get(k, 0) + 1
    dup = [{"path": k[0], "method": k[1], "count": n}
           for k, n in seen.items() if n > 1]

    # operationId 冲突（空 operationId 视为无冲突源，框架内置路由已排除）
    op_ids: dict[str, list[str]] = {}
    for r in ops:
        oid = r["operation_id"] or ""
        if not oid:
            continue
        op_ids.setdefault(oid, []).append(f"{r['method']} {r['path']}")
    op_id_conflicts = {k: v for k, v in op_ids.items() if len(v) > 1}

    # 规范里声明了 requestBody 的端点（有 pydantic 的才算）
    declared_body = []
    for path, item in (spec.get("paths") or {}).items():
        if path in BUILTIN_PATHS:
            continue
        for method, op in item.items():
            if method.lower() not in ("get", "post", "put", "delete", "patch"):
                continue
            rb = op.get("requestBody")
            if rb and rb.get("content", {}).get("application/json", {}).get("schema"):
                declared_body.append(f"{method.upper()} {path}")

    # 嵌套函数导致的端点重名（Python 层，不影响 operationId）
    name_counts: dict[str, int] = {}
    for r in ops:
        name_counts[r["name"]] = name_counts.get(r["name"], 0) + 1
    dup_names = {k: v for k, v in name_counts.items() if v > 1}

    by_prefix: dict[str, int] = {}
    for r in ops:
        seg = r["path"].strip("/").split("/")[0]
        by_prefix[seg] = by_prefix.get(seg, 0) + 1

    return {
        "path_count": len(spec_paths),
        "operation_count": len(ops),
        "non_schema_ops": [r for r in rows if not r["in_spec"]],
        "non_schema_paths": sorted({r["path"] for r in rows if not r["in_spec"]}),
        "schema_count": len(schemas),
        "schema_names": sorted(schemas),
        "missing_response_model": missing_rm,
        "raw_body": raw_body,
        "dup_path_method": dup,
        "operation_id_conflicts": op_id_conflicts,
        "declared_request_body": declared_body,
        "dup_function_names": dup_names,
        "by_prefix": dict(sorted(by_prefix.items())),
        "openapi_version": spec.get("openapi"),
        "title": spec.get("info", {}).get("title"),
        "version": spec.get("info", {}).get("version"),
    }


def render_md(summary: dict[str, Any], rows: list[dict[str, Any]],
              json_out: Path, selfcheck: str) -> str:
    L: list[str] = []
    a = L.append

    a("# 05 · OpenAPI 契约导出（机器可读）")
    a("")
    rel_json = json_out.relative_to(ROOT).as_posix() if json_out.is_relative_to(ROOT)         else json_out.as_posix()
    a(f"- 生成命令：`.venv-p0/Scripts/python.exe tools/export_openapi.py "
      f"--json {rel_json} --md docs/refactor/05-openapi.md`")
    a(f"- 契约文件：`{json_out.as_posix()}`（OpenAPI {summary['openapi_version']}，"
      f"title=`{summary['title']}`，version=`{summary['version']}`）")
    a("- 应用构造：`build_app(store, registry, logger, headless=False, internal_token=...)`，"
      "四个 router 全挂（`webai2api/app.py:199-203` gateway/admin/system，"
      "`webai2api/app.py:111-114` internal）。`tests/conftest.py:9-16` 只负责 sys.path 与 "
      "`WEBAI2API_EDITION=pro`，测试各自 `build_app`（`tests/test_admin_opencode_api.py:66`、"
      "`tests/test_internal_api.py:34`）；本脚本取两者并集，故 headless=False + internal_token 同时给。")
    a("- 注意：仓库 `.gitignore:15` 忽略了 `/tools/`，本脚本在该路径下不会自动进版本库；"
      "要随 PR 提交需 `git add -f tools/export_openapi.py`，或把脚本副本放到 "
      "`docs/refactor/tools/`。")
    a("- 隔离措施：临时 SQLite 库（`tempfile.mkdtemp`），未启动常驻服务、未访问网络；"
      "构建前把 `qwen_relay.start_memory_guard` 替换为 no-op（运行时替换，不改源码），"
      "避免留下扫 relay_state 的守护线程——它不影响路由表。")
    a("")

    a("## 1. 概览")
    a("")
    a("| 指标 | 数值 |")
    a("| --- | --- |")
    a(f"| paths 数 | **{summary['path_count']}** |")
    a(f"| operations 数（含 method 展开） | {summary['operation_count']} |")
    a(f"| 不进 schema 的框架路由（app 上可访问，"
      f"{len(summary['non_schema_paths'])} 条路径 / {len(summary['non_schema_ops'])} 个 operation） | "
      f"{', '.join('`' + p + '`' for p in summary['non_schema_paths'])} |")
    a(f"| components.schemas 数 | **{summary['schema_count']}**"
      f"（{', '.join('`' + s + '`' for s in summary['schema_names'])}） |")
    a(f"| 缺 response_model 的 operations | {len(summary['missing_response_model'])} |")
    a(f"| 请求体裸 dict（无 pydantic）的 operations | {len(summary['raw_body'])} |")
    a(f"| 规范中声明了 JSON requestBody 的 operations | {len(summary['declared_request_body'])} |")
    a(f"| path+method 完全重复 | {len(summary['dup_path_method'])} |")
    a(f"| operationId 冲突 | {len(summary['operation_id_conflicts'])} |")
    a("")
    a("按一级前缀分布（业务路由）：" + "，".join(f"`/{k}` = {v}" for k, v in summary["by_prefix"].items()))
    a("")
    a("**结论：业务实体的 schema 数为 0。** `components.schemas` 里只有 FastAPI 自动生成的 "
      "`HTTPValidationError` / `ValidationError` 两个校验错误壳，规范里 **0 个 requestBody**。"
      "该契约只描述了路径、方法、查询参数与 200 状态的响应类型（业务端点的 "
      "`application/json` 的 schema 是空对象 `{}`）。对前端类型生成而言，它只能产出 paths 的 "
      "URL/方法表，产不出任何实体类型——这是本次导出最重要的发现。")
    a("")

    a("## 2. paths 全量清单")
    a("")
    a("| # | 方法 | 路径 | 源文件:行 | response_model | 响应类型 | 请求体解析 |")
    a("| --- | --- | --- | --- | --- | --- | --- |")
    spec_rows = [r for r in rows if r["in_spec"]]
    for i, r in enumerate(spec_rows, 1):
        rm = "有" if r["response_model"] else "**缺**"
        kinds = "、".join(r["response_kinds"]) or "JSON 隐式"
        if r.get("response_via"):
            kinds = f"{kinds}（{r['response_via']}() 内）"
        body = "、".join(r["body_markers"]) or "—"
        if r.get("body_via"):
            body = f"{body}（{r['body_via']}() 内）"
        a(f"| {i} | {r['method']} | `{r['path']}` | `{r['file']}:{r['line']}` | {rm} "
          f"| {kinds} | `{body}` |")
    a("")
    a("说明：响应类型列取自 handler 源码里出现的响应类；`JSON 隐式` 表示直接返回 dict，"
      "由 FastAPI 默认 `JSONResponse` 序列化——OpenAPI 里对应的 schema 是 `{}`。")
    if summary["non_schema_ops"]:
        a("")
        a("另有 " f"{len(summary['non_schema_ops'])} 个 operation（"
          f"{len(summary['non_schema_paths'])} 条路径，含 HEAD 镜像）由框架提供、不进 schema（"
          + "、".join(f"`{r['method']} {r['path']}`" for r in summary["non_schema_ops"])
          + "），由 FastAPI 自带 docs/OpenAPI 端点提供，不做契约统计。")
        a("")

    a("## 3. 缺 response_model 的端点清单（逐条 文件:行）")
    a("")
    a(f"共 **{len(summary['missing_response_model'])}** 条，占全部业务 operation 的 "
      f"{len(summary['missing_response_model']) * 100 // max(1, summary['operation_count'])}%。"
      "FastAPI 在无 response_model 时把响应按 `JSONResponse`/原样返回，OpenAPI 里对应 200 "
      "只写 `application/json` 而**不展开字段**——前端无法据此生成类型。")
    a("")
    a("| 方法 | 路径 | 源文件:行 | 建议模型（仅文档，不改源码） | 已核实字段 / 依据 |")
    a("| --- | --- | --- | --- | --- |")
    for r in summary["missing_response_model"]:
        curated = CURATED.get((r["method"], r["path"]))
        model = curated["model"] if curated else suggest_model(r["path"], r["method"])
        if curated:
            fields = curated["fields"] + f"（`{curated['evidence']}`）"
        elif r.get("return_keys"):
            fields = ("`" + ", ".join(r["return_keys"]) + "`"
                      "（AST 提取自 `return {...}` 字面量）")
        else:
            fields = "未核（返回变量/分支多，AST 无字面量）"
        a(f"| {r['method']} | `{r['path']}` | `{r['file']}:{r['line']}` | `{model}` | {fields} |")
    a("")
    a("落地顺序建议：先补 `/v1/models`、`/v1/chat/completions`、`/health`、"
      "`/admin/api/state`（前端/插件直接消费），再补其余 admin 端点的"
      "`AdminEnvelope{ok: bool, error?: str, ...}` 泛型信封——所有 admin handler 都以 "
      "`{\"ok\": ...}` 开头返回（`webai2api/admin_api.py:180,204-213,240` 可证）。")
    a("")

    a("## 4. 请求体没有 pydantic 模型（裸 dict）的端点清单")
    a("")
    a(f"共 **{len(summary['raw_body'])}** 条。这些 handler 统一用 `await request.json()` / "
      "`_json(request)` / `_body(request)` 手工取值，因此 OpenAPI 中**没有 requestBody**，"
      "前端只能靠读源码猜字段。")
    a("")
    a("| 方法 | 路径 | 源文件:行 | 解析方式 | 关键字段（源码取值） |")
    a("| --- | --- | --- | --- | --- |")
    BODY_FIELDS = {
        ("POST", "/admin/api/login"): "password, no_password（admin_api.py:184-188）",
        ("POST", "/admin/api/accounts"): "provider, name, auth_token, device_id, settings_token, cookie, proxy, egress, note（admin_api.py:277-297）",
        ("POST", "/v1/chat/completions"): "messages, model, stream…（OpenAI Chat 入参；gateway.py:516-524 校验 messages）",
        ("POST", "/v1/messages"): "model, messages, system, max_tokens, stream（Anthropic Messages 入参）",
        ("POST", "/admin/api/keys"): "name, models, limits, note 等（admin_api.py:894 起）",
        ("POST", "/admin/api/settings"): "任意设置键（admin_api.py:1082 起）",
        ("POST", "/internal/accounts"): "platform + 账号字段（internal_api.py:80 起）",
        ("POST", "/admin/api/system/autostart"): "enabled（system_api.py:88 起）",
        ("POST", "/admin/api/system/usage/clean"): "retain_days 等（system_api.py:106 起）",
    }
    for r in summary["raw_body"]:
        keys = BODY_FIELDS.get((r["method"], r["path"]), "见源码")
        how = "、".join(r["body_markers"])
        if r.get("body_via"):
            how = f"{how}（{r['body_via']}() 内）"
        a(f"| {r['method']} | `{r['path']}` | `{r['file']}:{r['line']}` | "
          f"`{how}` | {keys} |")
    a("")
    a("注：`（xxx() 内）` 表示真正的 `request.json()` 在被调用的内部函数里（解析器沿闭包下钻两层），"
      "handler 本身只有一行转调，直接搜 handler 源码会漏掉。`见源码` 表示该 handler 按分支"
      "从 body 里零散取值，没有稳定的键集合。")
    a("")

    a("## 5. 命名冲突与 schema 复用问题")
    a("")
    a(f"1. **没有实体 schema，谈不上复用**：`components.schemas` 只有 **{summary['schema_count']}** 个条目"
      f"（{('、'.join('`' + s + '`' for s in summary['schema_names'])) or '无'}），全部是 FastAPI 的校验错误壳，"
      "没有任何业务实体。同一实体（账号、Key、用量行）在 `/admin/api/state`、`/admin/api/accounts`、"
      "`/internal/accounts` 三处各返回一份 dict，字段名还不完全一致（internal 版本去掉凭证，"
      "见 `webai2api/internal_api.py:52-78`），既没有共享模型可复用，也因为无模型而无法被生成器合并。")
    a(f"2. **path+method 重复**：{len(summary['dup_path_method'])} 处。"
      + ("无重复，路径互不覆盖。" if not summary["dup_path_method"] else
         "；".join(f"`{d['method']} {d['path']}` × {d['count']}" for d in summary["dup_path_method"])))
    a(f"3. **operationId 冲突**：{len(summary['operation_id_conflicts'])} 组。"
      + ("FastAPI 生成的 operationId 全局唯一（嵌套函数名 + 路径哈希），可直接生成 TS 方法名。"
         if not summary["operation_id_conflicts"] else
         "；".join(f"`{k}` → {', '.join(v)}" for k, v in summary["operation_id_conflicts"].items())))
    a(f"4. **handler 函数重名**：{len(summary['dup_function_names'])} 组"
      + ("（" + "、".join(f"`{k}`×{v}" for k, v in summary["dup_function_names"].items()) + "）"
         if summary["dup_function_names"] else "")
      + "。都是各 router 工厂里的嵌套函数（每次新建闭包），不影响运行与 operationId；"
        "但读栈/打日志时同名函数无法区分来源路由（如 admin 与 internal 各有一个 `delete_account`）。")
    a("5. **同一路径双 router 前缀**：admin 与 system 两个 router 都声明了 `prefix=\"/admin/api\"`"
      "（`webai2api/admin_api.py:40`、`webai2api/system_api.py:18`），靠路径不重叠来共存；"
      "新增端点时必须确认不与另一边撞名，否则后者注册的会被前者吞掉。")
    a("")

    a("## 6. 用 openapi-typescript 生成前端类型的验证方法")
    a("")
    a("前提：契约已落盘。用 npx 按需拉取，不写进 package.json，不改前端工程：")
    a("")
    a("```bash")
    a("# 1) 从 JSON 生成类型（Node 18+）")
    a(f"npx --yes openapi-typescript@7 {rel_json} -o /tmp/tscheck/schema.d.ts")
    a("")
    a("# 2) 校验生成的 d.ts 能过 tsc（注意：必须用 -p 指定包，npx typescript@5 tsc 会报 could not determine executable）")
    a("npx --yes -p typescript@5 tsc --noEmit --strict /tmp/tscheck/schema.d.ts")
    a("")
    a("# 3) 断言（期望值就是本机这次实测出来的数）")
    a("grep -c '^    \"/' /tmp/tscheck/schema.d.ts                 # 期望 54（paths 键）")
    a("grep -c '\"application/json\": unknown' /tmp/tscheck/schema.d.ts  # 期望 58（59 个 operation 里 58 个 200 是 unknown）")
    a("grep -c 'export interface components' /tmp/tscheck/schema.d.ts   # 期望 1，schemas 内仅 2 个校验错误壳")
    a("grep -c 'ChatCompletion' /tmp/tscheck/schema.d.ts                # 期望 0（无实体模型）")
    a("```")
    a("")
    a("**本机实跑结果（2026-12-19，Node v24.19.0 / openapi-typescript 7.13.0）**：")
    a("")
    a("```text")
    a("$ npx --yes openapi-typescript@7 docs/refactor/openapi.json -o /tmp/tscheck/schema.d.ts")
    a("✨ openapi-typescript 7.13.0")
    a("🚀 docs/refactor/openapi.json → C:/Users/drx/AppData/Local/Temp/tscheck/schema.d.ts [50.9ms]")
    a("EXIT:0")
    a("")
    a("$ grep -c '^    \"/' /tmp/tscheck/schema.d.ts")
    a("54")
    a("$ grep -c '\"application/json\": unknown' /tmp/tscheck/schema.d.ts")
    a("58")
    a("$ grep -c 'export interface components' /tmp/tscheck/schema.d.ts")
    a("1")
    a("$ npx --yes -p typescript@5 tsc --noEmit --strict /tmp/tscheck/schema.d.ts")
    a("EXIT:0（无输出）")
    a("```")
    a("")
    a("生成物里 `chat_completions_v1_chat_completions_post` 的 200 响应就是 "
      "`content: { \"application/json\": unknown }`，`requestBody?: never`——"
      "与「无 response_model、无 requestBody」的结论逐字对应。")
    a("")
    a("预期判读：")
    a(f"- `paths` 应出现 **{summary['path_count']}** 个键；框架的 "
      f"{len(summary['non_schema_paths'])} 条路由（/docs 等）不进 schema，不在 paths 里；")
    a(f"- `components.schemas` 只有 {summary['schema_count']} 个："
      f"{'、'.join('`' + s + '`' for s in summary['schema_names']) or '无'}；"
      "业务 operation 的 200 响应退化为 `unknown`——**这就是「契约不完整」的可执行证据**；")
    a("- 补齐第 3 节的 response_model 后重跑本脚本再跑上面命令，`components.schemas` 计数应 >2 "
      "且 TS 里 200 响应变成具体类型；这是验收标准。")
    a("")
    a("在仓库内不落 node_modules 的替代验证（仅本机）：`npx` 会把缓存放到用户 npm 缓存目录，"
      "仓库不变；若目标机完全离线，用 `openapi-typescript` 的纯 JS 分发版塞进 `tools/` 子目录，"
      "命令换成 `node tools/openapi-typescript/bin/cli.js <json> -o <out>`。")
    a("")

    a("## 7. 自检记录（真实输出）")
    a("")
    a("```text")
    a(selfcheck.rstrip())
    a("```")
    a("")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="docs/refactor/openapi.json")
    ap.add_argument("--md", default="docs/refactor/05-openapi.md")
    args = ap.parse_args()

    json_out = (ROOT / args.json).resolve() if not Path(args.json).is_absolute() \
        else Path(args.json)
    md_out = (ROOT / args.md).resolve() if not Path(args.md).is_absolute() \
        else Path(args.md)
    json_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.parent.mkdir(parents=True, exist_ok=True)

    app = build_app()
    spec = app.openapi()
    rows = collect_routes(app)
    summary = analyze(app, spec, rows)

    # 落 JSON 并回读校验
    json_out.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    with json_out.open("r", encoding="utf-8") as fh:
        reloaded = json.load(fh)
    # 独立再用标准库 json.tool 走一遍（子进程，排除本进程缓存）
    import subprocess
    tool = subprocess.run([sys.executable, "-m", "json.tool", str(json_out)],
                          capture_output=True)

    lines = [
        f"$ .venv-p0/Scripts/python.exe tools/export_openapi.py --json {args.json} --md {args.md}",
        f"paths 数        : {summary['path_count']}（另有 {len(summary['non_schema_ops'])} 个 "
        f"framework operation 不进 schema）",
        f"operations 数   : {summary['operation_count']}",
        f"schemas 数      : {summary['schema_count']} "
        f"{summary['schema_names']}",
        f"缺 response_model: {len(summary['missing_response_model'])}",
        f"裸 dict 请求体   : {len(summary['raw_body'])}",
        f"JSON 回读校验    : ok, paths={len(reloaded.get('paths', {}))}, "
        f"schemas={len(reloaded.get('components', {}).get('schemas', {}))}, "
        f"openapi={reloaded.get('openapi')}",
        f"json.tool 校验   : returncode={tool.returncode}, "
        f"stderr={(tool.stderr.decode('utf-8', 'replace').strip() or '空')[:120]}",
        f"JSON 落盘        : {json_out} ({json_out.stat().st_size} bytes)",
        f"MD   落盘        : {md_out}",
    ]
    selfcheck = "\n".join(lines)

    md_out.write_text(render_md(summary, rows, json_out, selfcheck), encoding="utf-8")
    print(selfcheck)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())