"""前端调用面盘查（只读）：从 web/index.html 静态提取所有后端路径调用。

用法：
    .venv-p0/Scripts/python.exe docs/refactor/tools/scan_frontend_calls.py

做法：正则抓 api('...') / fetch('...') / api(`...`) 的首参字面量，把
`'+X+'` 与 `${X}` 归一成 `{var}`，输出「归一化路径 → 首个行号」清单。
不做运行时验证（不启服务），只做字面量与拼接形态的静态判定。
"""
from __future__ import annotations

import re
from pathlib import Path

HTML = Path(__file__).resolve().parents[3] / "webai2api" / "web" / "index.html"


def first_arg(text: str, open_idx: int) -> str:
    """从 '(' 之后取第一个实参的完整表达式，直到顶层 ',' 或 ')'。"""
    i = open_idx
    depth = 0
    quote = ""
    out = []
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\":
                out.append(text[i + 1] if i + 1 < len(text) else "")
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch in "([{":
            depth += 1
            out.append(ch)
            i += 1
            continue
        if ch in ")]}":
            if depth == 0:
                break
            depth -= 1
            out.append(ch)
            i += 1
            continue
        if ch == "," and depth == 0:
            break
        out.append(ch)
        i += 1
    return "".join(out).strip()


def norm(raw: str) -> str:
    """把表达式归一成路径模式：`'/keys/'+id+'/detail'+qs` → /keys/{var}/detail{var}"""
    s = raw
    s = re.sub(r"\$\{[^}]*\}", "{var}", s)
    # 字符串字面量之间的拼接：'a'+id+'b' → 只保留引号内的字面量
    parts = re.findall(r"'([^']*)'|\"([^\"]*)\"|`([^`]*)`", s)
    literals = "".join(a or b or c for a, b, c in parts)
    # 每个 + 拼接处若带变量，插入 {var}
    if "+" in s.replace("++", ""):
        # 粗略：按 + 分段，非纯字面量段记 {var}
        segs = re.split(r"\+", s)
        rebuilt = []
        for seg in segs:
            seg = seg.strip()
            if not seg:
                continue
            m = re.match(r"^(['\"`])(.*)\1$", seg, re.S)
            if m:
                rebuilt.append(re.sub(r"\$\{[^}]*\}", "{var}", m.group(2)))
            else:
                rebuilt.append("")
        out = ""
        for idx, seg in enumerate(rebuilt):
            out += seg
            if idx < len(rebuilt) - 1 and not seg.endswith("{var}"):
                out += "{var}"
        s = out
    else:
        s = literals
    s = re.sub(r"\{var\}+", "{var}", s)
    s = s.replace("{var}{var}", "{var}")
    return s


def main() -> int:
    text = HTML.read_text(encoding="utf-8")
    lines = text.splitlines()

    hits: dict[str, tuple[int, str]] = {}
    for name in ("api", "fetch"):
        for m in re.finditer(r"\b" + name + r"\(", text):
            raw = first_arg(text, m.end()).strip()
            line = text.count("\n", 0, m.start()) + 1
            key = norm(raw)
            if key.startswith("/"):
                hits.setdefault(key, (line, name))

    print("== 前端调用的路径（归一化，{var}=运行时拼接）==")
    for key in sorted(hits):
        line, kind = hits[key]
        print(f"{line}\t{kind}\t{key}")

    print("\n== 其它可能的网络入口（非 api()/fetch 字面量）==")
    for i, ln in enumerate(lines, 1):
        if re.search(r"(EventSource|XMLHttpRequest|src=|href=|location\.)", ln) and (
            "/admin" in ln or "/v1" in ln or "/internal" in ln
        ):
            print(f"{i}\t{ln.strip()[:160]}")

    print(f"\n字面量调用点去重后：{len(hits)} 条；文件行数：{len(lines)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())