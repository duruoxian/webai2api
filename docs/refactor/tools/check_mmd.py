"""对 docs/refactor/flows/*.mmd 做结构自检（不依赖 mermaid 运行时）。

检查项：
1. 文件非空（>0 字节，且至少 2 行有效内容）
2. 首个有效行是合法的 Mermaid 图类型关键字
3. 逐行括号/引号平衡；flowchart 的 subgraph 与 end 配对；
   sequenceDiagram 的 alt/opt/loop/par/critical 与 end 配对
4. 统计节点/边（flowchart）或参与者/消息（sequenceDiagram）
5. 禁止出现 cantrust（下一版删除）

用法：
    python -I docs/refactor/tools/check_mmd.py docs/refactor/flows
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

VALID_TYPES = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "stateDiagram-v2",
    "stateDiagram",
    "classDiagram",
    "erDiagram",
    "journey",
    "gantt",
    "pie",
    "mindmap",
    "timeline",
    "quadrantChart",
    "gitGraph",
)

FLOW_ARROWS = ("<-->", "-.->", "==>", "-->", "---", "~~~", "--x", "--o")
SEQ_ARROWS = ("-->>", "->>", "-->", "->", "--x", "-x")
SEQ_BLOCKS = ("alt", "opt", "loop", "par", "critical", "rect", "box")
KEYWORDS = {
    "flowchart", "graph", "subgraph", "end", "direction", "style", "classDef",
    "class", "linkStyle", "click", "TD", "TB", "LR", "RL", "BT",
    "sequenceDiagram", "participant", "actor", "autonumber", "Note", "over",
    "left", "right", "of", "stateDiagram-v2", "state", "as",
}

NODE_DEF = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(\[\[|\[\(|\(\(|\{\{|\[|\{|\(|>)")
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def strip_quotes(line: str) -> str:
    return re.sub(r'"[^"]*"', '""', line)


def check_file(path: Path) -> dict:
    raw = path.read_bytes()
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    effective = [
        ln.strip() for ln in lines
        if ln.strip() and not ln.strip().startswith("%%")
    ]
    problems: list[str] = []

    if not raw:
        problems.append("文件为空")
    if not effective:
        problems.append("没有有效行")
        return {
            "file": path.name, "bytes": len(raw), "type": "", "lines": len(lines),
            "nodes": 0, "edges": 0, "blocks": 0, "ok": False, "problems": problems,
        }

    first = effective[0]
    head = first.split()[0].rstrip(":;")
    if head not in VALID_TYPES:
        problems.append(f"首行不是合法图类型: {first[:60]}")

    is_seq = head in ("sequenceDiagram",)
    is_flow = head in ("flowchart", "graph")

    # 逐行引号与括号平衡（剥掉引号内容后再数 ASCII 括号）
    for i, ln in enumerate(lines, 1):
        if ln.count('"') % 2:
            problems.append(f"第 {i} 行引号不成对")
        body = strip_quotes(ln)
        for left, right, name in (("[", "]", "方括号"), ("{", "}", "花括号"), ("(", ")", "圆括号")):
            if body.count(left) != body.count(right):
                problems.append(f"第 {i} 行{name}不平衡: {ln.strip()[:60]}")

    subgraphs = 0
    subgraph_total = 0
    seq_blocks = 0
    seq_block_total = 0
    for ln in lines:
        s = ln.strip()
        if is_flow:
            if s.startswith("subgraph ") or s == "subgraph":
                subgraphs += 1
                subgraph_total += 1
            elif s == "end":
                subgraphs -= 1
        if is_seq:
            head2 = s.split(" ")[0]
            if head2 in SEQ_BLOCKS:
                seq_blocks += 1
                seq_block_total += 1
            elif s == "end" and seq_blocks:
                seq_blocks -= 1
    balance = subgraphs if is_flow else seq_blocks
    if is_flow and subgraphs != 0:
        problems.append(f"subgraph 与 end 未配平（差 {subgraphs}）")
    if is_seq and seq_blocks != 0:
        problems.append(f"alt/opt/loop 与 end 未配平（差 {seq_blocks}）")

    if "cantrust" in text.lower():
        problems.append("出现禁用词 cantrust")

    nodes: set[str] = set()
    edges = 0
    messages = 0
    participants: set[str] = set()

    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("%%") or s.startswith("subgraph "):
            continue
        if s.startswith(("style ", "classDef ", "class ", "linkStyle ", "click ", "direction ")):
            continue
        body = strip_quotes(s)
        if is_seq:
            m = re.match(r"(participant|actor)\s+([A-Za-z_][A-Za-z0-9_]*)", s)
            if m:
                participants.add(m.group(2))
                continue
            if s.startswith("Note "):
                continue
            hits = [a for a in SEQ_ARROWS if a in body]
            if hits:
                messages += 1
            continue
        # flowchart
        for m in NODE_DEF.finditer(body):
            ident = m.group(1)
            if ident not in KEYWORDS:
                nodes.add(ident)
        arrow_hits = 0
        for a in FLOW_ARROWS:
            arrow_hits = body.count(a)
            if arrow_hits:
                edges += arrow_hits
                break
        if arrow_hits:
            for part in re.split("|".join(re.escape(a) for a in FLOW_ARROWS), body):
                part = part.strip().strip("|").strip()
                if part and part not in KEYWORDS:
                    for w in WORD.findall(part):
                        if w not in KEYWORDS:
                            nodes.add(w)

    if is_flow and (not nodes or not edges):
        problems.append("节点或边数为 0")
    if is_seq and (not participants or not messages):
        problems.append("参与者或消息数为 0")

    return {
        "file": path.name,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest()[:12],
        "type": head,
        "lines": len(lines),
        "nodes": len(nodes),
        "edges": edges,
        "participants": len(participants),
        "messages": messages,
        "blocks": seq_block_total if is_seq else subgraph_total,
        "balance": balance,
        "ok": not problems,
        "problems": problems,
    }


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("用法: check_mmd.py <dir>")
        return 2
    root = Path(argv[1]).resolve()
    files = sorted(root.glob("*.mmd"))
    if not files:
        print(f"目录下没有 .mmd：{root}")
        return 1
    results = [check_file(p) for p in files]
    print(f"目录: {root}")
    print(f"文件数: {len(results)}")
    print()
    header = f"{'文件':<26}{'字节':>8}{'类型':<17}{'行':>5}{'节点/参与者':>12}{'边/消息':>9}{'块':>4}{'配平':>5}  结果"
    print(header)
    for r in results:
        n = r.get("participants", r["nodes"]) if r["type"] == "sequenceDiagram" else r["nodes"]
        e = r.get("messages", r["edges"]) if r["type"] == "sequenceDiagram" else r["edges"]
        print(
            f"{r['file']:<26}{r['bytes']:>8}{r['type']:<17}{r['lines']:>5}"
            f"{n:>12}{e:>9}{r.get('blocks', 0):>4}{r.get('balance', 0):>5}  "
            f"{'OK' if r['ok'] else 'FAIL'}"
        )
        for p in r["problems"]:
            print(f"    - {p}")
    print()
    print("明细 JSON:")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    bad = [r for r in results if not r["ok"]]
    print()
    print(f"结论: {len(results) - len(bad)}/{len(results)} 通过")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))