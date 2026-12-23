"""golden 自检：录制两次 → 字节一致 → 与已提交样本一致 → 回放全绿。

用法（仓库根）：
    .venv-p0/Scripts/python.exe tools/golden_openai/selfcheck.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from harness import ROOT
from record import DEFAULT_OUT, record_all
from replay import load_records, replay_all

REQUIRED_KEYS = {
    "case", "request", "upstream_frames", "our_sse_chunks", "our_json", "expect",
}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_schema(path: Path) -> list[str]:
    problems = []
    for i, rec in enumerate(load_records(path), 1):
        missing = REQUIRED_KEYS - set(rec)
        if missing:
            problems.append(f"第 {i} 行缺字段 {sorted(missing)}")
        req = rec.get("request") or {}
        if req.get("method") != "POST" or req.get("path") != "/v1/chat/completions":
            problems.append(f"第 {i} 行 request 路径不是 POST /v1/chat/completions")
        exp = rec.get("expect") or {}
        if len(str(exp.get("body_sha256") or "")) != 64:
            problems.append(f"第 {i} 行 expect.body_sha256 非法")
    return problems


def main() -> int:
    if not DEFAULT_OUT.exists():
        print(f"缺少已提交样本：{DEFAULT_OUT}")
        return 1
    with tempfile.TemporaryDirectory(prefix="golden-selfcheck-") as td:
        t1 = Path(td) / "run1.ndjson"
        t2 = Path(td) / "run2.ndjson"
        r1 = record_all(t1)
        r2 = record_all(t2)
        ok_repeat = t1.read_bytes() == t2.read_bytes()
        ok_fixture = t1.read_bytes() == DEFAULT_OUT.read_bytes()

        problems = check_schema(DEFAULT_OUT)
        passed, total, failures = replay_all(DEFAULT_OUT)

        cases = {r["case"] for r in r1}
        print()
        print("== selfcheck ==")
        print(f"records={len(r1)} (run2={len(r2)})  cases={len(cases)}")
        print(f"fixture_bytes={DEFAULT_OUT.stat().st_size}  fixture_sha256={sha(DEFAULT_OUT)}")
        print(f"repeat_byte_identical={ok_repeat}")
        print(f"fixture_matches_fresh_record={ok_fixture}")
        print(f"schema_problems={problems or 'none'}")
        print(f"replay={passed}/{total} failures={failures or 'none'}")
        ok = (
            ok_repeat and ok_fixture and not problems
            and passed == total and not failures
            and len(r1) == len(r2)
        )
        print("SELFCHECK", "GREEN" if ok else "RED")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())