"""同名方法「函数体」相似度：剥掉签名、docstring、厂商名后再比对。

与 dup_method_scan.py 的区别：那个用整段源文本（含 docstring 与 def 行），
docstring 措辞差异会把 _forced_retry 之类的真实重复压到 0.8 以下。本脚本
只比**可执行语句**，并把 GlmError/KimiError/QwenError 与日志里的厂商名
统一成 <P>，回答「逻辑是不是同一份」。

用法：.venv-p0/Scripts/python.exe docs/refactor/checklist/tools/body_sim.py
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

ROOT = Path(__file__).resolve().parents[4]
ADAPTERS = ROOT / "webai2api" / "adapters"

TARGETS = ["_forced_retry", "cleanup_stale_sessions", "_conv_key", "_store_conv",
           "_throttle_wait", "_cached_conv", "stream_chat_completion"]
VENDOR = re.compile(r"glmerror|kimierror|qwenerror|deepseek|chatglm|glm|kimi|qwen", re.I)


def iter_py(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                yield Path(dirpath) / fn


def strip_docstring(fn: ast.FunctionDef, text: str) -> str:
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    if not body:
        return ""
    start = body[0].lineno
    end = getattr(body[-1], "end_lineno", start)
    lines = text.splitlines()[start - 1:end]
    dedent = len(lines[0]) - len(lines[0].lstrip())
    return "\n".join(ln[dedent:] for ln in lines)


def toks(src: str) -> str:
    try:
        ts = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, IndentationError):
        return re.sub(r"\s+", " ", src)
    out = [t.string for t in ts if t.type not in (tokenize.COMMENT, tokenize.NL)]
    s = " ".join(out)
    return VENDOR.sub("<P>", re.sub(r"\s+", " ", s)).strip()


def main() -> int:
    found: dict[str, list[tuple[str, int, str]]] = {m: [] for m in TARGETS}
    for path in iter_py(ADAPTERS):
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in found:
                found[node.name].append((rel, node.lineno, toks(strip_docstring(node, text))))
    for m, hits in found.items():
        if len(hits) < 2:
            print(f"{m}: 只有 1 份实现，跳过")
            continue
        print(f"\n## {m}（{len(hits)} 份，仅比函数体）")
        for i in range(len(hits)):
            for j in range(i + 1, len(hits)):
                a, b = hits[i], hits[j]
                r = difflib.SequenceMatcher(None, a[2], b[2]).ratio()
                same = "IDENTICAL" if a[2] == b[2] else "near"
                print(f"  {r:.3f} {same:<9} {a[0]}:{a[1]} ~ {b[0]}:{b[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())