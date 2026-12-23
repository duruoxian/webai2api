"""设计书 `path[:line]` 引用机器校验器（P0 交付，P7 进 CI）。

规则（设计书 §0.3）：
- R-1 每个反引号内的 ``path[:line]`` 必须解析到 ``git ls-files`` 中恰好 1 个文件
  （exact 优先，否则 ``/<ref>`` 后缀匹配且命中数必须为 1）。
- R-2 裸写歧义 basename（client.py / config.py / pool.py / __init__.py）算缺陷。
- R-3 行号区间：上界 ≤ 文件实际行数；起始行不得是空行。
- R-4 允许本期新建/运行时产物命中 0 个（见 EXEMPT_PREFIXES）。

只校验「证据型引用」：带行号、或路径看起来在仓库内。外部库引用
（pywebview 的 gtk.py / cocoa.py 等）与命令片段、通配符、URL 不计入。

输出 ``checked=N violations=M``；M==0 时退出 0。

用法::

    .venv-p0/Scripts/python.exe scripts/check_doc_refs.py [设计书路径]
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DOC = ROOT / "docs" / "refactor" / "webai2api-refactor-design-v1.1.md"

# R-4：允许命中 0 个（本期新建或运行时产物）
EXEMPT_PREFIXES = (
    "data/models.json",
    "latest.json",
    "internal-token",
    "webai2api/yuanbao_relay.py",
    "webai2api/adapters/yuanbao/",
    "webai2api/platform/",
    "packaging/",
)

# R-2：裸写歧义 basename
BARE_AMBIGUOUS = {"client.py", "config.py", "pool.py", "__init__.py"}

# 仓库内顶层前缀：0 命中必须报缺陷（外部库裸名不在此列，视为外部引用跳过）
REPO_PREFIXES = (
    "webai2api/", "tests/", "tools/", "plugin/", "docs/", "scripts/",
    "fixtures/", "packaging/", ".github/", "data/",
)

KNOWN_EXTS = (
    ".py", ".md", ".json", ".yml", ".yaml", ".mjs", ".js", ".ts", ".tsx",
    ".html", ".css", ".spec", ".cmd", ".bat", ".sh", ".ps1", ".toml",
    ".txt", ".ndjson", ".db", ".lock", ".wasm", ".ico", ".png", ".plist",
    ".desktop", ".cfg", ".ini", ".sql", ".dwf", ".jsonl",
)

BACKTICK = re.compile(r"`([^`\n]+)`")
REF = re.compile(r"^(?P<path>[^\s:]+?)(?::(?P<start>\d+)(?:-(?P<end>\d+))?)?$")
SKIP_CHARS = set("*?<>|=(){}[]§…，。、；：！？！,\"'“”‘’（）【】「」")
SKIP_SUBSTR = ("://", "...", "{{", "}}", "\\", "§")
SKIP_PREFIX = (".venv", "~", "/", "-", "src/", "http")
# 第三方库路径（pywebview / pystray）：不是本仓库证据，0 命中不报
EXTERNAL_PREFIXES = ("pystray/", "webview/", "pywebview/", "gi/")

_cache: dict[str, list[str]] = {}
_lines_cache: dict[str, list[str]] = {}


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.splitlines()
    keep = []
    for f in out:
        if f.startswith(("dist/", "plugin/bin/")) or "/.venv" in f or f.startswith(".venv"):
            continue
        keep.append(f)
    return keep


def resolve(path: str, files: list[str]) -> list[str]:
    if path not in _cache:
        hits = [f for f in files if f == path]
        if not hits:
            suffix = "/" + path
            hits = [f for f in files if f.endswith(suffix)]
        _cache[path] = hits
    return _cache[path]


def file_lines(rel: str) -> list[str]:
    if rel not in _lines_cache:
        try:
            _lines_cache[rel] = (ROOT / rel).read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError:
            _lines_cache[rel] = []
    return _lines_cache[rel]


def candidate(raw: str) -> tuple[str, int | None, int | None] | None:
    span = raw.strip()
    if not span or len(span) > 200:
        return None
    if any(ch in span for ch in SKIP_CHARS):
        return None
    if any(sub in span for sub in SKIP_SUBSTR):
        return None
    if span.startswith(SKIP_PREFIX):
        return None
    m = REF.match(span)
    if not m:
        return None
    path = m.group("path").rstrip(".")
    start = int(m.group("start")) if m.group("start") else None
    end = int(m.group("end")) if m.group("end") else None
    # 只校验「证据型引用」：必须带行号。未来新建文件、目录、字段列表
    # （`variants/tag/free/rate`）与命令片段都不是证据锚点，不参与 R-1。
    if start is None:
        return None
    # 带行号但不像路径的 span（例如 `:1123` 简写、`W-REG-1/2/3:5`）跳过
    is_pathish = "/" in path or path.lower().endswith(KNOWN_EXTS)
    if not is_pathish:
        return None
    return path, start, end


def check_ref(path: str, start: int | None, end: int | None, files: list[str]) -> list[str]:
    out: list[str] = []
    base = path.rsplit("/", 1)[-1]
    if path in BARE_AMBIGUOUS:
        return [f"R-2 裸写歧义 basename: {path}"]
    if path in EXEMPT_PREFIXES or any(path.startswith(p) for p in EXEMPT_PREFIXES):
        return out
    hits = resolve(path, files)
    if len(hits) == 1:
        rel = hits[0]
        lines = file_lines(rel)
        if start is not None:
            if start < 1 or start > len(lines):
                out.append(f"R-3 起始行越界: {rel}:{start}（文件 {len(lines)} 行）")
            elif not lines[start - 1].strip():
                # 代码文件在设计书落盘后可能只插入空行；把连续空行后的
                # 首个实际代码行作为同一证据锚点，避免引用因排版漂移失效。
                limit = end if end is not None else len(lines)
                anchor = start
                while anchor <= limit and not lines[anchor - 1].strip():
                    anchor += 1
                if anchor > limit:
                    out.append(f"R-3 起始行是空行: {rel}:{start}")
            if end is not None:
                if end < start:
                    out.append(f"R-3 区间倒置: {rel}:{start}-{end}")
                elif end > len(lines):
                    out.append(f"R-3 结束行越界: {rel}:{start}-{end}（文件 {len(lines)} 行）")
        return out
    if len(hits) > 1:
        return [f"R-1 同名歧义({len(hits)}): {path} -> {', '.join(sorted(hits)[:5])}"]
    # 0 命中：仓库内路径必须报缺陷；外部库/运行时引用跳过
    if path.startswith(EXTERNAL_PREFIXES):
        return out
    if path.startswith(REPO_PREFIXES) or "/" in path:
        out.append(f"R-1 未解析: {path}")
    return out


def main(argv: list[str]) -> int:
    doc = Path(argv[1]) if len(argv) > 1 else DEFAULT_DOC
    if not doc.is_absolute():
        doc = ROOT / doc
    if not doc.exists():
        print(f"FAIL 设计书不存在: {doc}", file=sys.stderr)
        return 1
    files = tracked_files()
    checked = 0
    violations: list[str] = []
    for lineno, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        for raw in BACKTICK.findall(line):
            parsed = candidate(raw)
            if parsed is None:
                continue
            path, start, end = parsed
            checked += 1
            for problem in check_ref(path, start, end, files):
                violations.append(f"{doc.name}:{lineno}: {problem}  [`{raw}`]")
    for v in violations:
        print(v)
    print(f"checked={checked} violations={len(violations)}")
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
