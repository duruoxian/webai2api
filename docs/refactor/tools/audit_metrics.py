#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""webai2api 后端债务量化脚本（只读源码 + 打包产物，不启动服务）。

用法：
    .venv-p0/Scripts/python.exe docs/refactor/tools/audit_metrics.py \
        --root .

输出 7 个分节，每节都以「数字 + 文件:行」为最小单位：
  [1] blocking        run_in_threadpool 调用点 / urllib.request / requests / curl_cffi
  [2] longest         AST 函数体行数排行（前 15）
  [3] duplicates      同名函数出现在 >=3 个源文件（含各自行号）
  [4] global-state    模块级可变容器 + 锁位置与保护对象
  [5] substitution    import ... as 别名替换 / setattr / sys.modules 改写
  [6] error-scatter   首包探测 / 换号 / 冷却标记 三类逻辑的落点
  [7] deps-size       pyproject 依赖数 + PyInstaller 产物体积构成
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

SRC_DIRS = ("webai2api",)
EXTRA_FILES = ("run.py",)
SKIP_PARTS = {"__pycache__", ".venv", ".venv-p0", "dist", "build", ".git"}

LOCK_CTORS = ("Lock", "RLock", "Condition", "Semaphore", "BoundedSemaphore", "Event")


# ─────────────────────────── 基础扫描 ───────────────────────────
def rel(root: Path, p: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def iter_py(root: Path) -> list[Path]:
    out: list[Path] = []
    for d in SRC_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if SKIP_PARTS & set(p.parts):
                continue
            out.append(p)
    for f in EXTRA_FILES:
        p = root / f
        if p.is_file():
            out.append(p)
    return out


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def parse(p: Path) -> ast.Module:
    return ast.parse(read_text(p), filename=str(p))


def hits(lines: list[str], pattern: re.Pattern[str]) -> list[int]:
    return [i for i, line in enumerate(lines, 1) if pattern.search(line)]


# ─────────────────────────── [1] 同步阻塞 ───────────────────────────
THREADPOOL_RE = re.compile(r"run_in_threadpool\s*\(")
THREADPOOL_IMPORT_RE = re.compile(r"^\s*(from\s+\S+\s+import\s+.*\brun_in_threadpool\b|import\s+.*\brun_in_threadpool\b)")
URLLIB_IMPORT_RE = re.compile(r"^\s*(import\s+urllib|from\s+urllib)")
URLLIB_RE = re.compile(r"urllib\.request|urllib\.parse|urlopen\s*\(")
URLLIB_REQUEST_RE = re.compile(r"urllib\.request|\burlopen\(")
URLLIB_PARSE_RE = re.compile(r"urllib\.parse")
REQUESTS_RE = re.compile(r"(?<![\w.])requests\.(?:get|post|put|delete|Session|request)\b|^\s*import\s+requests\b|^\s*from\s+requests\b")
CURL_RE = re.compile(r"curl_cffi")


def sec_blocking(root: Path, files: list[Path]) -> dict:
    tp_calls: dict[str, list[int]] = {}
    tp_imports: dict[str, list[int]] = {}
    urllib: dict[str, list[int]] = {}
    urllib_imports: dict[str, list[int]] = {}
    urllib_req: dict[str, list[int]] = {}
    requests_: dict[str, list[int]] = {}
    curl: dict[str, list[int]] = {}
    total_tp = 0

    for p in files:
        r = rel(root, p)
        lines = read_text(p).splitlines()
        imp = [i for i in hits(lines, THREADPOOL_IMPORT_RE)]
        calls = [i for i in hits(lines, THREADPOOL_RE)
                 if not THREADPOOL_IMPORT_RE.search(lines[i - 1])]
        if calls:
            tp_calls[r] = calls
            total_tp += len(calls)
        if imp:
            tp_imports[r] = imp
        uimp = [i for i in hits(lines, URLLIB_IMPORT_RE)]
        u = [i for i in hits(lines, URLLIB_RE) if i not in uimp]
        if u:
            urllib[r] = u
        if uimp:
            urllib_imports[r] = uimp
        ur = [i for i in u if URLLIB_REQUEST_RE.search(lines[i - 1])]
        if ur:
            urllib_req[r] = ur
        rq = [i for i in hits(lines, REQUESTS_RE) if "curl_cffi" not in lines[i - 1]]
        if rq:
            requests_[r] = rq
        cc = hits(lines, CURL_RE)
        if cc:
            curl[r] = cc

    return {
        "tp_calls": tp_calls,
        "tp_imports": tp_imports,
        "tp_total": total_tp,
        "urllib": urllib,
        "urllib_imports": urllib_imports,
        "urllib_req": urllib_req,
        "requests": requests_,
        "curl": curl,
    }


def sec_async_ratio(root: Path, files: list[Path]) -> dict:
    """每个目录下 async def / 总 def 的比例：说明适配器层是不是 100% 同步。"""
    buckets: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # [sync, async]
    for p in files:
        r = rel(root, p)
        parts = r.split("/")
        top = "/".join(parts[:2]) if len(parts) > 2 else (parts[0] if len(parts) > 1 else "(root)")
        tree = parse(p)
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                buckets[top][1] += 1
            elif isinstance(node, ast.FunctionDef):
                buckets[top][0] += 1
    return {k: {"sync": v[0], "async": v[1]} for k, v in buckets.items()}


# ─────────────────────────── [2] 最长函数 ───────────────────────────
def _own_lines(node: ast.AST) -> int:
    """函数体行数减去直接嵌套的 def/class 块（衡量"可单测的自有逻辑"）。"""
    total = (getattr(node, "end_lineno", node.lineno) or node.lineno) - node.lineno + 1
    sub = 0

    def walk(stmt_list):
        nonlocal sub
        for ch in stmt_list:
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                sub += (ch.end_lineno or ch.lineno) - ch.lineno + 1
                continue
            for field in ("body", "orelse", "finalbody"):
                inner = getattr(ch, field, None)
                if isinstance(inner, list):
                    walk([x for x in inner if isinstance(x, ast.AST)])
            for h in getattr(ch, "handlers", []) or []:
                walk(h.body)

    walk(node.body)
    return max(total - sub, 1)


def func_lengths(root: Path, files: list[Path]) -> list[dict]:
    rows: list[dict] = []

    for p in files:
        tree = parse(p)
        r = rel(root, p)
        stack: list[str] = []

        class V(ast.NodeVisitor):
            def visit_ClassDef(self, node: ast.ClassDef):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            def _fn(self, node):
                name = ".".join(stack + [node.name]) if stack else node.name
                end = getattr(node, "end_lineno", node.lineno) or node.lineno
                args = [a.arg for a in node.args.args]
                if node.args.vararg:
                    args.append("*" + node.args.vararg.arg)
                if node.args.kwarg:
                    args.append("**" + node.args.kwarg.arg)
                rows.append({
                    "file": r,
                    "line": node.lineno,
                    "end": end,
                    "lines": end - node.lineno + 1,
                    "own": _own_lines(node),
                    "name": name,
                    "kind": "async" if isinstance(node, ast.AsyncFunctionDef) else "sync",
                    "args": len(args),
                    "is_method": bool(stack),
                    "nested": any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                  for n in ast.walk(node) if n is not node),
                })

            def visit_FunctionDef(self, node):
                self._fn(node)
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            def visit_AsyncFunctionDef(self, node):
                self._fn(node)
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

        V().visit(tree)
    rows.sort(key=lambda x: (-x["lines"], x["file"], x["line"]))
    return rows


def sec_identical_bodies(root: Path, files: list[Path], min_lines: int = 8) -> dict:
    """按 ast.dump 归一化哈希找"逐字复制"的函数体（忽略行号/格式/注释）。"""
    import hashlib

    groups: dict[str, list[tuple[str, int, str, int]]] = defaultdict(list)
    for p in files:
        tree = parse(p)
        r = rel(root, p)
        stack: list[str] = []

        class V(ast.NodeVisitor):
            def visit_ClassDef(self, node):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            def _fn(self, node):
                end = getattr(node, "end_lineno", node.lineno) or node.lineno
                if end - node.lineno + 1 < min_lines:
                    return
                try:
                    clone = ast.parse(ast.unparse(node)).body[0]
                except Exception:  # noqa: BLE001
                    return
                if isinstance(clone, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    clone.name = "F"
                dump = ast.dump(clone, annotate_fields=True, include_attributes=False)
                h = hashlib.sha1(dump.encode()).hexdigest()[:12]
                groups[h].append((r, node.lineno, ".".join(stack + [node.name]),
                                  end - node.lineno + 1))

            visit_FunctionDef = _fn
            visit_AsyncFunctionDef = _fn

        V().visit(tree)

    out = []
    for h, occ in groups.items():
        files_in = {o[0] for o in occ}
        if len(occ) >= 2 and len(files_in) >= 2:
            out.append({"hash": h, "copies": len(occ), "files": len(files_in),
                        "lines": occ[0][3], "occ": sorted(occ, key=lambda o: (o[0], o[1]))})
    out.sort(key=lambda x: (-x["copies"], -x["lines"]))
    return {"groups": out}


# ─────────────────────────── [3] 跨文件重复 ───────────────────────────
def sec_duplicates(root: Path, files: list[Path]) -> dict:
    where: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    for p in files:
        tree = parse(p)
        r = rel(root, p)
        stack: list[str] = []

        class V(ast.NodeVisitor):
            def visit_ClassDef(self, node: ast.ClassDef):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            def _fn(self, node):
                qual = ".".join(stack + [node.name]) if stack else node.name
                where[node.name].append((r, node.lineno, qual))

            visit_FunctionDef = _fn
            visit_AsyncFunctionDef = _fn

        V().visit(tree)

    dups = {}
    for name, occ in where.items():
        file_set = {o[0] for o in occ}
        if len(file_set) >= 3:
            dups[name] = sorted(occ, key=lambda o: (o[0], o[1]))
    return dups


# ─────────────────────────── [4] 全局可变状态 + 锁 ───────────────────────────
MUTABLE_CALLS = {"dict", "list", "set", "defaultdict", "deque", "OrderedDict",
                 "Counter", "WeakValueDictionary", "WeakKeyDictionary"}
LOCK_CALLS = set(LOCK_CTORS) | {"asyncio.Lock", "asyncio.Semaphore"}


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name):
            return f.id
        if isinstance(f, ast.Attribute):
            base = _call_name(f.value) if isinstance(f.value, ast.Attribute) else (
                f.value.id if isinstance(f.value, ast.Name) else "")
            return f"{base}.{f.attr}" if base else f.attr
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _is_mutable_value(node: ast.AST) -> tuple[bool, str]:
    if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp,
                        ast.SetComp, ast.GeneratorExp)):
        return True, type(node).__name__
    if isinstance(node, ast.Call):
        n = _call_name(node)
        short = n.split(".")[-1]
        if short in MUTABLE_CALLS:
            return True, short
        if short in LOCK_CALLS:
            return True, "lock:" + short
    return False, ""


def _guarded_names(tree: ast.AST, lock_expr: str, scope_class: str | None) -> list[str]:
    """粗粒度推断：with <lock> 体内被读写的 self.<attr> / 模块级名字。"""
    out: Counter[str] = Counter()

    for node in ast.walk(tree):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        ctxs = []
        for item in node.items:
            e = item.context_expr
            if isinstance(e, ast.Attribute):
                ctxs.append("self." + e.attr if isinstance(e.value, ast.Name) and e.value.id == "self" else e.attr)
            elif isinstance(e, ast.Name):
                ctxs.append(e.id)
        if lock_expr not in ctxs:
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self":
                if sub.attr.startswith("_") and not sub.attr.endswith("lock"):
                    out["self." + sub.attr] += 1
            elif isinstance(sub, ast.Name) and sub.id.isupper():
                out[sub.id] += 1
    return [k for k, _ in out.most_common(4)]


def sec_global_state(root: Path, files: list[Path]) -> dict:
    module_state: list[dict] = []
    instance_locks: list[dict] = []
    module_locks: list[dict] = []

    for p in files:
        tree = parse(p)
        r = rel(root, p)

        for node in tree.body:
            targets = []
            value = None
            if isinstance(node, ast.Assign):
                targets = [t for t in node.targets if isinstance(t, ast.Name)]
                value = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets = [node.target]
                value = node.value
            if not targets:
                continue
            ann = ""
            if isinstance(node, ast.AnnAssign) and node.annotation is not None:
                try:
                    ann = ast.unparse(node.annotation)
                except Exception:
                    ann = ""
            for t in targets:
                mutable = False
                kind = ""
                if value is not None:
                    mutable, kind = _is_mutable_value(value)
                elif ann:
                    low = ann.lower()
                    if "dict" in low or "list" in low or "set[" in low or "deque" in low:
                        mutable, kind = True, ann
                if not mutable:
                    continue
                entry = {"file": r, "line": node.lineno, "name": t.id, "kind": kind, "ann": ann}
                if kind.startswith("lock:"):
                    entry["guarded"] = _guarded_names(tree, t.id, None)
                    module_locks.append(entry)
                else:
                    entry["mutations"] = sorted({
                        n.lineno for n in ast.walk(tree)
                        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == t.id
                        and isinstance(n.ctx, ast.Store)
                    } | {
                        n.lineno for n in ast.walk(tree)
                        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == t.id
                        and n.func.attr in {"append", "add", "update", "setdefault", "pop", "clear", "extend", "insert"}
                    })[:6]
                    module_state.append(entry)

        # 实例锁：self._x = threading.Lock() / asyncio.Lock()
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            for fn in ast.walk(cls):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(fn):
                    if not isinstance(node, ast.Assign):
                        continue
                    if not isinstance(node.value, ast.Call):
                        continue
                    nm = _call_name(node.value)
                    if nm.split(".")[-1] not in LOCK_CALLS:
                        continue
                    for t in node.targets:
                        if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                                and t.value.id == "self"):
                            lock_expr = "self." + t.attr
                            instance_locks.append({
                                "file": r, "line": node.lineno, "class": cls.name,
                                "name": lock_expr, "kind": nm,
                                "guarded": _guarded_names(cls, lock_expr, cls.name),
                            })

    seen = set()
    uniq = []
    for e in instance_locks:
        k = (e["file"], e["line"], e["name"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    return {"module_state": module_state, "module_locks": module_locks, "instance_locks": uniq}


# ─────────────────────────── [5] 隐式替换 ───────────────────────────
def sec_substitution(root: Path, files: list[Path]) -> dict:
    aliases: list[dict] = []
    patches: list[dict] = []

    for p in files:
        r = rel(root, p)
        tree = parse(p)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.asname and a.asname != a.name.split(".")[0]:
                        aliases.append({"file": r, "line": node.lineno,
                                        "src": a.name, "alias": a.asname,
                                        "form": f"import {a.name} as {a.asname}"})
            elif isinstance(node, ast.ImportFrom):
                if node.module == "__future__":
                    continue
                mod = "." * (node.level or 0) + (node.module or "")
                for a in node.names:
                    if a.asname and a.asname != a.name:
                        aliases.append({"file": r, "line": node.lineno,
                                        "src": f"{mod}.{a.name}", "alias": a.asname,
                                        "form": f"from {mod} import {a.name} as {a.asname}"})

        lines = read_text(p).splitlines()
        for i, line in enumerate(lines, 1):
            s = line.strip()
            if re.match(r"setattr\(", s) or ".setattr(" in s:
                patches.append({"file": r, "line": i, "kind": "setattr", "text": s[:110]})
            elif re.search(r"sys\.modules\[", s) and "=" in s:
                patches.append({"file": r, "line": i, "kind": "sys.modules", "text": s[:110]})
            elif re.search(r"\b_\w*urlopen\b\s*=|urllib\.request\.urlopen\s*=", s):
                patches.append({"file": r, "line": i, "kind": "urlopen-rebind", "text": s[:110]})

    # 只保留"真替换"：别名与原名字不同语义（requests -> _curl_requests 这类）
    risky = [a for a in aliases if a["src"].split(".")[-1] != a["alias"]
             and not a["alias"].startswith("_")]
    local_alias = [a for a in aliases if a["alias"].startswith("_")]
    return {"aliases": aliases, "risky": risky, "local": local_alias, "patches": patches}


# ─────────────────────────── [6] 错误分类散落 ───────────────────────────
CATS = {
    "first_packet": re.compile(r"首包|first_chunk|_take_until_content|_chunk_has_payload|_event_has_payload|_error_of_event|prefix\s*=\s*await"),
    "switch_account": re.compile(r"registry\.pick\(|exclude=|MAX_ACCOUNT_TRIES|_apply_failure\(|tried\.add|pick_by_id"),
    "cooldown": re.compile(r"mark_bad\(|cooldown_until|cooldowns\(|note_auth_failure|RATE_COOLDOWN|冷却|封禁"),
    "429_retry": re.compile(r"rate_limit_retries|_bump\(\"rate_limit\"|\b429\b.*(retry|重试|sleep)|resp\.status == 429|status == 429"),
}


def sec_error_scatter(root: Path, files: list[Path]) -> dict:
    per_file: dict[str, dict[str, list[int]]] = {}
    for p in files:
        r = rel(root, p)
        lines = read_text(p).splitlines()
        d = {}
        for cat, rx in CATS.items():
            h = hits(lines, rx)
            if h:
                d[cat] = h
        if d:
            per_file[r] = d

    cross = {r: sorted(d) for r, d in per_file.items() if len(d) >= 2}
    totals = {cat: sum(len(d.get(cat, [])) for d in per_file.values()) for cat in CATS}
    return {"per_file": per_file, "cross": cross, "totals": totals}


# ─────────────────────────── [7] 依赖与体积 ───────────────────────────
def sec_deps_size(root: Path) -> dict:
    out: dict = {}
    pj = root / "pyproject.toml"
    if pj.is_file():
        data = tomllib.loads(read_text(pj))
        deps = data.get("project", {}).get("dependencies", [])
        out["deps"] = deps
        out["dep_count"] = len(deps)
        out["py_requires"] = data.get("project", {}).get("requires-python", "")
        out["version"] = data.get("project", {}).get("version", "")
    rd = root / "requirements-dev.txt"
    if rd.is_file():
        out["dev_deps"] = [l.strip() for l in read_text(rd).splitlines()
                           if l.strip() and not l.strip().startswith("#")]

    spec = root / "webai2api.spec"
    if spec.is_file():
        tree = parse(spec)
        datas_items = 0
        appended = 0
        collect_pkgs: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "datas" for t in node.targets):
                if isinstance(node.value, ast.List):
                    datas_items = len(node.value.elts)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "append" and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id == "datas":
                appended += 1
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "collect_all" and node.args:
                a = node.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    collect_pkgs.append(a.value)
                elif isinstance(a, ast.Name):
                    collect_pkgs.append("<" + a.id + ">")
        # spec 里 for pkg in ("uvicorn", ...): collect_all(pkg) 的静态展开
        loop_pkgs: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name) \
                    and isinstance(node.iter, (ast.Tuple, ast.List)):
                body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
                if "collect_all" in body:
                    for e in node.iter.elts:
                        if isinstance(e, ast.Constant) and isinstance(e.value, str):
                            loop_pkgs.append(e.value)
        out["spec_datas_literal"] = datas_items
        out["spec_datas_append"] = appended
        out["spec_collect_pkgs"] = sorted(set(collect_pkgs))
        out["spec_collect_loop"] = loop_pkgs

    dist = root / "dist" / "webai2api"
    if dist.is_dir():
        def size(p: Path) -> int:
            if p.is_file():
                return p.stat().st_size
            return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
        out["dist_total"] = size(dist)
        internal = dist / "_internal"
        if internal.is_dir():
            out["dist_internal"] = size(internal)
            top = []
            for e in internal.iterdir():
                top.append((e.name, size(e)))
            top.sort(key=lambda x: -x[1])
            out["dist_top"] = top[:12]
        exe = dist / "webai2api.exe"
        if exe.is_file():
            out["exe_size"] = exe.stat().st_size
    sc = root / "dist-sidecar"
    if sc.is_dir():
        zips = sorted(sc.glob("*.zip"))
        if zips:
            out["sidecar_zip"] = (zips[0].name, zips[0].stat().st_size)
    return out


# ─────────────────────────── 输出 ───────────────────────────
def human(n: int) -> str:
    return f"{n/1048576:.1f}MB" if n >= 1048576 else f"{n/1024:.0f}KB"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--limit", type=int, default=20, help="每节最多打印行数")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    files = iter_py(root)
    total_lines = sum(len(read_text(p).splitlines()) for p in files)

    print(f"# root={root.as_posix()}")
    print(f"# py_files={len(files)} total_lines={total_lines}")

    # [1]
    b = sec_blocking(root, files)
    print("\n[1] BLOCKING")
    print(f"run_in_threadpool 调用点总数 = {b['tp_total']}，分布在 {len(b['tp_calls'])} 个文件；"
          f"另有 import 行 {sum(len(v) for v in b['tp_imports'].values())} 处")
    for r, ls in b["tp_imports"].items():
        print(f"  tp-import {r}:{ls}")
    rows = sorted(b["tp_calls"].items(), key=lambda kv: -len(kv[1]))
    for r, ls in rows[:8]:
        print(f"  tp {r}: {len(ls)} 处 line={ls}")
    print(f"urllib 家族使用行 {sum(len(v) for v in b['urllib'].values())} 行 / {len(b['urllib'])} 文件"
          f"（其中 urllib.request/urlopen {sum(len(v) for v in b['urllib_req'].values())} 行 / {len(b['urllib_req'])} 文件）")
    print(f"  urllib import 行 {sum(len(v) for v in b['urllib_imports'].values())} 处 / {len(b['urllib_imports'])} 文件")
    for r, ls in sorted(b["urllib_req"].items(), key=lambda kv: -len(kv[1])):
        print(f"  urllib.request {r}: {len(ls)} 行 line={ls}")
    print(f"requests 库直接使用: {sum(len(v) for v in b['requests'].values())} 行 / {len(b['requests'])} 文件 {list(b['requests'])}")
    print(f"curl_cffi 命中 {sum(len(v) for v in b['curl'].values())} 行 / {len(b['curl'])} 文件")
    for r, ls in sorted(b["curl"].items(), key=lambda kv: -len(kv[1]))[:5]:
        print(f"  curl_cffi {r}: {len(ls)} 行 line={ls[:10]}")

    # [2]
    fl = func_lengths(root, files)
    ar = sec_async_ratio(root, files)
    print("\n[2] LONGEST FUNCTIONS (top 15, AST)")
    print(f"函数总数 = {len(fl)}；>100 行 = {sum(1 for x in fl if x['lines'] > 100)}；"
          f">200 行 = {sum(1 for x in fl if x['lines'] > 200)}；>300 行 = {sum(1 for x in fl if x['lines'] > 300)}；"
          f"含嵌套 def 的 = {sum(1 for x in fl if x['nested'])}")
    print("  async 比例: " + ", ".join(
        f"{k}: sync={v['sync']} async={v['async']}" for k, v in sorted(ar.items())))
    for i, x in enumerate(fl[:15], 1):
        print(f"  {i:2d}. {x['name']:<44} {x['lines']:>4} 行(自有 {x['own']:>4})  "
              f"{x['file']}:{x['line']}  ({x['kind']}, {x['args']} args)")
    top_own = sorted(fl, key=lambda x: -x["own"])[:8]
    print("  按自有行数 top8: " + ", ".join(f"{x['name'].split('.')[-1]}={x['own']}" for x in top_own))

    # [3]
    dups = sec_duplicates(root, files)
    dunder = {k: v for k, v in dups.items() if k.startswith("__") and k.endswith("__")}
    real_dups = {k: v for k, v in dups.items() if k not in dunder}
    print("\n[3] CROSS-FILE DUPLICATES (same name in >=3 files)")
    print(f"同名跨 >=3 文件的方法/函数 = {len(dups)} 个（其中 dunder {list(dunder)} 共覆盖 "
          f"{len({o[0] for v in dunder.values() for o in v})} 文件；业务方法 {len(real_dups)} 个）")
    for name, occ in sorted(real_dups.items(), key=lambda kv: (-len({o[0] for o in kv[1]}), kv[0])):
        fs = sorted({o[0] for o in occ})
        print(f"  {name}: {len(fs)} 文件 -> " + ", ".join(f"{o[0]}:{o[1]}" for o in occ[:8]))

    ib = sec_identical_bodies(root, files)
    print(f"[3b] 逐字复制函数体（AST 归一化哈希，>=8 行）: {len(ib['groups'])} 组")
    for g in ib["groups"][:10]:
        print(f"  组 {g['hash']}: {g['copies']} 份 / {g['files']} 文件 / {g['lines']} 行 -> " +
              ", ".join(f"{o[0]}:{o[1]}({o[2].split('.')[-1]})" for o in g["occ"][:6]))

    # [4]
    gs = sec_global_state(root, files)
    print("\n[4] GLOBAL STATE & LOCKS")
    print(f"模块级可变容器 = {len(gs['module_state'])}；模块级锁 = {len(gs['module_locks'])}；"
          f"实例锁 = {len(gs['instance_locks'])}")
    state_sorted = sorted(gs["module_state"], key=lambda e: (not e["name"].startswith("_"), len(e.get("mutations") or []) == 0))
    for e in state_sorted[:14]:
        print(f"  state {e['file']}:{e['line']} {e['name']} kind={e['kind']} mut@{e['mutations']}")
    for e in gs["module_locks"][:8]:
        print(f"  modlock {e['file']}:{e['line']} {e['name']} kind={e['kind']} guarded={e['guarded']}")
    lock_files = Counter(e["file"] for e in gs["instance_locks"])
    print(f"  实例锁文件分布 top: {lock_files.most_common(8)}")
    for e in sorted(gs["instance_locks"], key=lambda x: x["file"])[:14]:
        print(f"  lock {e['file']}:{e['line']} {e['class']}.{e['name']} guarded={e['guarded']}")

    # [5]
    sub = sec_substitution(root, files)
    print("\n[5] IMPLICIT SUBSTITUTION")
    print(f"别名导入总数 = {len(sub['aliases'])}（其中风险别名 {len(sub['risky'])}，下划线私用别名 {len(sub['local'])}）")
    for a in sub["risky"][:10]:
        print(f"  risky {a['file']}:{a['line']} {a['form']}")
    shadow = [a for a in sub["local"] if re.search(r"(requests|urllib|http)", a["src"])]
    for a in shadow[:10]:
        print(f"  shadow {a['file']}:{a['line']} {a['form']}")
    print(f"setattr/sys.modules/urlopen 重绑定 = {len(sub['patches'])} 处")
    for pt in sub["patches"][:10]:
        print(f"  patch {pt['file']}:{pt['line']} [{pt['kind']}] {pt['text']}")

    # [6]
    es = sec_error_scatter(root, files)
    print("\n[6] ERROR CLASSIFICATION SCATTER")
    print("四类标记行数: " + ", ".join(f"{k}={v}" for k, v in es["totals"].items()))
    print(f"同时含 >=2 类逻辑的文件 = {len(es['cross'])}")
    for r, cats in sorted(es["cross"].items(), key=lambda kv: -len(kv[1])):
        detail = ", ".join(f"{c}:{len(es['per_file'][r][c])}" for c in cats)
        print(f"  {r} -> {detail}")
    for cat in CATS:
        fs = [(r, len(d[cat])) for r, d in es["per_file"].items() if cat in d]
        fs.sort(key=lambda x: -x[1])
        print(f"  {cat} 落点({len(fs)} 文件): " + ", ".join(f"{r}={n}" for r, n in fs[:10]))

    # [7]
    ds = sec_deps_size(root)
    print("\n[7] DEPS & SIZE")
    print(f"version={ds.get('version')} requires-python={ds.get('py_requires')} "
          f"runtime_deps={ds.get('dep_count')} dev_deps={len(ds.get('dev_deps', []))}")
    print("  deps: " + ", ".join(ds.get("deps", [])))
    print(f"spec datas 字面量={ds.get('spec_datas_literal')} append={ds.get('spec_datas_append')} "
          f"collect_all={ds.get('spec_collect_pkgs')} + loop={ds.get('spec_collect_loop')}")
    if "dist_total" in ds:
        print(f"dist total={human(ds['dist_total'])} internal={human(ds.get('dist_internal', 0))} "
              f"exe={human(ds.get('exe_size', 0))}")
    top = ds.get("dist_top", [])
    if top:
        print("  _internal top: " + ", ".join(f"{n}={human(s)}" for n, s in top[:10]))
    if "sidecar_zip" in ds:
        print(f"sidecar zip: {ds['sidecar_zip'][0]} = {human(ds['sidecar_zip'][1])}")

    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())