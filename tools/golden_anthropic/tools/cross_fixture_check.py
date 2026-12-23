"""跨面格式互操作验证：同一个 loader / 同一个完整性校验器吃两份 fixture。

这是「NDJSON 字段与 OpenAI 面保持同构，P1 用同一个回放器」这句话的可执行证据：

    D:/study/项目/webai2api/.venv-p0/Scripts/python.exe \
        tools/golden_anthropic/tools/cross_fixture_check.py

校验三件事（只读，不改任何文件）：
1. 两份文件顶层键集合、键序完全一致；
2. expect 子对象键集合、键序完全一致；
3. 用 golden_harness.load_cases + check_fixture_integrity 逐条跑两份文件，
   expect 里的 body_bytes / body_sha256 / sse_events 必须都能对上。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HARNESS_DIR = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(HARNESS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from golden_harness import (  # noqa: E402
    Checker,
    check_fixture_integrity,
    load_cases,
)

OPENAI_FIXTURE = ROOT / "fixtures" / "golden" / "openai" / "chat_completions.ndjson"
ANTHROPIC_FIXTURE = ROOT / "fixtures" / "golden" / "anthropic" / "anthropic.ndjson"


def cross_check(openai_path: Path = OPENAI_FIXTURE,
                anthropic_path: Path = ANTHROPIC_FIXTURE) -> tuple[bool, dict]:
    """返回 (是否通过, 摘要)。任一文件缺失则如实报告缺失而不是猜。"""
    missing = [str(p) for p in (openai_path, anthropic_path) if not p.exists()]
    if missing:
        return False, {"error": f"缺文件: {missing}"}

    oa = load_cases(openai_path)
    an = load_cases(anthropic_path)
    failures: list[str] = []

    oa_keys, an_keys = list(oa[0].keys()), list(an[0].keys())
    if oa_keys != an_keys:
        failures.append(f"顶层键不一致：openai={oa_keys} anthropic={an_keys}")
    oa_ek, an_ek = list(oa[0]["expect"].keys()), list(an[0]["expect"].keys())
    if oa_ek != an_ek:
        failures.append(f"expect 键不一致：openai={oa_ek} anthropic={an_ek}")

    checks = 0
    for label, cases in (("openai", oa), ("anthropic", an)):
        for case in cases:
            chk = Checker(f"{label}:{case['case']}")
            check_fixture_integrity(case, chk)
            checks += chk.checks
            for f in chk.failures:
                failures.append(f"{label}:{case['case']}: {f}")

    return not failures, {
        "openai_cases": len(oa),
        "anthropic_cases": len(an),
        "keys": oa_keys,
        "expect_keys": oa_ek,
        "checks": checks,
        "failures": failures,
    }


def main() -> int:
    ok, s = cross_check()
    if "error" in s:
        print(s["error"])
        return 1
    print(f"openai case {s['openai_cases']} 条 / anthropic case {s['anthropic_cases']} 条")
    print(f"顶层键（{len(s['keys'])} 个）: {s['keys']}")
    print(f"expect 键（{len(s['expect_keys'])} 个）: {s['expect_keys']}")
    print(f"同一完整性校验器跑了 {s['checks']} 项断言，失败 {len(s['failures'])}")
    for f in s["failures"][:10]:
        print(" - " + f)
    print("跨面互操作：" + ("通过" if ok else "失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())