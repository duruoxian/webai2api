"""golden 回放器：按 NDJSON 重建脚本化上游，逐行比对字节基准。

用法（仓库根）：
    .venv-p0/Scripts/python.exe tools/golden_openai/replay.py [样本路径]
"""

from __future__ import annotations

import json
import sys
from collections import OrderedDict
from pathlib import Path

from harness import ROOT, Session, replay_line

DEFAULT_FIXTURE = ROOT / "fixtures" / "golden" / "openai" / "chat_completions.ndjson"


def load_records(path: Path) -> list[dict]:
    out = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"第 {lineno} 行不是合法 JSON：{exc}") from exc
    return out


def group(records: list[dict]) -> "OrderedDict[str, list[dict]]":
    groups: "OrderedDict[str, list[dict]]" = OrderedDict()
    for r in records:
        groups.setdefault(r.get("session") or r["case"], []).append(r)
    return groups


def replay_all(path: Path) -> tuple[int, int, list[str]]:
    records = load_records(path)
    failures: list[str] = []
    passed = 0
    for sess_name, items in group(records).items():
        accounts = items[0].get("accounts") or []
        session = Session(sess_name, accounts, mode="replay")
        try:
            for rec in items:
                try:
                    errors = replay_line(session, rec)
                except Exception as exc:  # noqa: BLE001
                    errors = [f"回放异常 {type(exc).__name__}: {exc}"]
                label = f"{rec['case']}#{rec.get('turn', 1)}"
                if errors:
                    failures.append(label)
                    print(f"FAIL {label}")
                    for e in errors:
                        print(f"     - {e}")
                else:
                    passed += 1
                    print(f"PASS {label}")
        finally:
            session.close()
    return passed, len(records), failures


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_FIXTURE
    passed, total, failures = replay_all(path)
    print()
    print(f"回放结果：{passed}/{total} 通过，{len(failures)} 失败")
    if failures:
        print(f"失败用例：{failures}")
        return 1
    print("回放全绿")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))