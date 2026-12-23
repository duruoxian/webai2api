"""统计七个适配器里同名方法的重复度（只读，不改任何既有文件）。

用法：
  .venv-p0/Scripts/python.exe docs/refactor/checklist/tools/dup_method_scan.py

输出：
  1) 每个方法名出现在多少个文件 / 多少个 def；
  2) 按「去掉注释与空白后的函数源文本」分组，报告哪几家的实现逐字相同；
  3) 同名方法的相似度（difflib）——逐字不同但只差标识符/日志文字的近重复。
"""
from __future__ import annotations

import ast
import difflib
import io
import os
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]  # webai2api 仓库根
# 默认只扫 adapters/（题目范围）；`--pkg` 扫整个 webai2api 包，
# 用于把「继承来的实现」也算进来（recorded 的 chat_completion 在 transport.py）。
SCOPE = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") \
    else ROOT / "webai2api" / "adapters"
ADAPTERS = SCOPE

METHODS = [
    "_throttle_wait",
    "_conv_key",
    "_cached_conv",
    "_store_conv",
    "_valid_token",
    "cleanup_stale_sessions",
    "_forced_retry",
    "chat_completion",
    "stream_chat_completion",
    "_access",
    "_anti_rate_limit_wait",
    "_resolve_conversation",
    "_store_after_response",
    "_stream_events",
]

EXCLUDE_DIRS = {"__pycache__"}


def iter_py(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                yield Path(dirpath) / fn


def strip_comments(src: str) -> str:
    """去掉注释与 docstring 后的 token 序列（字符串内容保留，因其常是协议文案）。"""
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, IndentationError):
        return src
    out = []
    for t in toks:
        if t.type in (tokenize.COMMENT, tokenize.NL):
            continue
        out.append(t.string)
    return " ".join(out)


def norm(src: str) -> str:
    s = strip_comments(src)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def main() -> int:
    files = list(iter_py(ADAPTERS))
    found: dict[str, list[tuple[str, int, str]]] = {m: [] for m in METHODS}
    parse_errors: list[str] = []

    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:  # pragma: no cover
            parse_errors.append(f"{path.relative_to(ROOT)}:{exc.lineno}")
            continue
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in found:
                    seg = ast.get_source_segment(text, node) or ""
                    found[node.name].append((rel, node.lineno, norm(seg)))

    print("== 1) 方法出现次数（def 计数 / 文件数） ==")
    rows = []
    for m in METHODS:
        hits = found[m]
        nfiles = len({h[0] for h in hits})
        if not hits:
            continue
        rows.append((m, len(hits), nfiles))
    for m, ndefs, nfiles in rows:
        print(f"{m:26s} defs={ndefs}  files={nfiles}")
        for rel, line, _ in found[m]:
            print(f"    {rel}:{line}")

    print()
    print("== 2) 逐字相同（normalize 后同哈希）分组 ==")
    for m in METHODS:
        hits = found[m]
        if len(hits) < 2:
            continue
        groups: dict[str, list[str]] = {}
        for rel, line, body in hits:
            groups.setdefault(body, []).append(f"{rel}:{line}")
        exact = [g for g in groups.values() if len(g) > 1]
        if exact:
            print(f"{m}: {len(exact)} 组逐字相同")
            for g in exact:
                print("    SAME -> " + " == ".join(g))
        else:
            print(f"{m}: 无逐字相同组（{len(hits)} 份实现互不相同）")

    print()
    print("== 3) 同名方法两两相似度 ≥0.80 的近重复对 ==")
    for m in METHODS:
        hits = found[m]
        if len(hits) < 2:
            continue
        pairs = []
        for i in range(len(hits)):
            for j in range(i + 1, len(hits)):
                a, b = hits[i], hits[j]
                r = difflib.SequenceMatcher(None, a[2], b[2]).ratio()
                if r >= 0.80:
                    pairs.append((r, f"{a[0]}:{a[1]}", f"{b[0]}:{b[1]}"))
        for r, x, y in sorted(pairs, reverse=True):
            print(f"{m}: {r:.3f}  {x}  ~  {y}")
        if not pairs:
            print(f"{m}: 无 ≥0.80 的近重复对")

    print()
    print("== 4) 汇总 ==")
    total_defs = sum(len(v) for v in found.values())
    print(f"扫描 py 文件数: {len(files)}")
    print(f"10+4 个候选方法 def 总数: {total_defs}")
    seven = [m for m in METHODS if found[m]]
    print(f"有定义的方法名: {len(seven)}")
    multi = [m for m in METHODS if len({h[0] for h in found[m]}) >= 3]
    print(f"在 ≥3 个文件里重复定义的方法: {len(multi)} -> {multi}")
    if parse_errors:
        print("解析失败文件: " + ", ".join(parse_errors))
    return 0


if __name__ == "__main__":
    sys.exit(main())