"""离线录包器：把 /v1/chat/completions 的 13 行 golden 写入 NDJSON。

用法（仓库根）：
    .venv-p0/Scripts/python.exe tools/golden_openai/record.py [输出路径]

默认输出：fixtures/golden/openai/chat_completions.ndjson
"""

from __future__ import annotations

import json
import sys
from collections import OrderedDict
from pathlib import Path

from harness import ROOT, Session, record_line
import scenarios

DEFAULT_OUT = ROOT / "fixtures" / "golden" / "openai" / "chat_completions.ndjson"


def group_cases(cases: list[dict]) -> "OrderedDict[str, list[dict]]":
    groups: "OrderedDict[str, list[dict]]" = OrderedDict()
    for c in cases:
        sess = c.get("session") or c["case"]
        groups.setdefault(sess, []).append(c)
    return groups


def record_all(out_path: Path) -> list[dict]:
    records: list[dict] = []
    for sess_name, items in group_cases(scenarios.CASES).items():
        accounts = items[0]["accounts"]
        assert all(i["accounts"] == accounts for i in items), sess_name
        session = Session(sess_name, accounts, mode="record")
        try:
            for item in items:
                records.append(record_line(session, item, turn=item.get("turn", 1)))
        finally:
            session.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(
        json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n"
        for r in records
    )
    out_path.write_text(data, encoding="utf-8", newline="\n")
    return records


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else DEFAULT_OUT
    records = record_all(out)
    cases = {r["case"] for r in records}
    raw = out.read_bytes()
    print(f"录制完成：{out}")
    print(f"  行数={len(records)}  case 数={len(cases)}  字节数={len(raw)}")
    print(f"  case 列表={sorted(cases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))